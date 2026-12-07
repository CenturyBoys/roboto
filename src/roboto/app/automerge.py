"""Auto-merge RESILIENTE (#370): fecha o laço no ÚLTIMO degrau — mergear o PR aprovado.

O auto-merge antigo (inline no review) era **one-shot e corria com a CI**: disparava assim que a
review aprovava ASSUMINDO "CI verde porque o impl chegou ao review", mas o check externo obrigatório
(ex.: `verify`) ainda rodava → `PUT /merge` dava **405** e ele desistia com "mergeie manual". Como o
poll só re-dispara em CI-vermelha/commit-novo, um PR aprovado+verde+limpo **encalhava mudo**: a
issue travava em `in-review`, o épico não avançava. (Visto ao vivo no `arenavalendo/main#515`.)

Aqui o laço é **idempotente e persistente**: a review MARCA o PR como `approved` no `pr_state`;
este tick mergeia os aprovados que estão `mergeable=CLEAN` (checa de verdade, não assume); re-tenta
até dar certo; e, após N falhas, **ESCALA ALTO** (comenta no PR + loga) em vez de encalhar.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from roboto.orchestrator.model import Error, PrState
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

_log = logging.getLogger(__name__)

# hook do Nível 2 (#376): (repo, pr_number) → enfileira o run do motor p/ resolver o conflito.
# Retorna True se a resolução está PENDENTE/em-curso (então o laço NÃO conta falha — espera o
# conflict run; ele escala sozinho se o motor não der conta). False = não dá p/ resolver → conta.
ConflictHook = Callable[[str, int], Awaitable[bool]]
# hook de ESCALADA (#384): (repo, pr_number, tries) → notifica o humano ATIVAMENTE (ex.: Telegram).
# Sem ele, a escalada só comentava no PR (enterrado) — um evento que PEDE ação humana ficava mudo.
EscalateHook = Callable[[str, int, int], Awaitable[None]]
_MAX_TRIES = 5  # tentativas de merge antes de escalar p/ humano (CI pendente conta como "wait")


# estados do GitHub em que a branch está ATRÁS da base (outro PR mergeou) e um rebase/update pode
# resolver — "só-behind" sempre, conflito trivial muitas vezes (o GitHub resolve no update-branch).
_STALE_STATES = frozenset({"behind", "dirty", "blocked"})


def should_automerge(
    st: PrState | None, *, mergeable_state: str, merged: bool, max_tries: int = _MAX_TRIES
) -> str:
    """DECISÃO pura do auto-merge resiliente. Retorna:
    - ``skip``: nada a fazer (não aprovado pelo fleet, já mergeado, ou sem estado);
    - ``escalate``: já falhou ``max_tries`` vezes → precisa de humano (não insiste mudo);
    - ``update``: aprovado mas a branch ficou ATRÁS da base (behind/dirty) → atualiza a branch
      (resolve a fila de PRs: #527 mergeou e deixou o #528 dirty — #374) ANTES de desistir/esperar;
    - ``wait``: aprovado mas ainda não ``clean`` por motivo transitório (CI pendente) → re-tenta;
    - ``merge``: aprovado + ``mergeable=clean`` + não-mergeado → mergeia agora."""
    if merged or st is None or not st.approved:
        return "skip"
    if st.merge_tries >= max_tries:
        return "escalate"
    if mergeable_state in _STALE_STATES:
        return "update"
    if mergeable_state != "clean":
        return "wait"
    return "merge"


class AutoMergeOps(Protocol):
    async def list_open_prs(self, repo: str) -> Result[list[tuple[int, str, str]], Error]: ...
    async def pr_merged(self, repo: str, number: int) -> Result[bool, Error]: ...
    async def pr_mergeable_state(self, repo: str, number: int) -> Result[str, Error]: ...
    async def merge_pr(self, repo: str, number: int) -> Result[bool, Error]: ...
    async def update_pr_branch(self, repo: str, number: int) -> Result[str, Error]: ...
    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]: ...


async def process_automerge_tick(
    github: AutoMergeOps, store: Store, *, tenant: str, repos: list[str],
    enabled: bool, max_tries: int = _MAX_TRIES,
    on_conflict: ConflictHook | None = None,
    on_escalate: EscalateHook | None = None,
) -> list[int]:
    """Laço periódico: por repo, p/ cada PR aberto APROVADO pelo fleet, mergeia quando `CLEAN`
    (re-tenta a cada tick); após N falhas, escala (comenta + loga) e para de insistir. Off = no-op.
    `on_conflict`: chamado quando o `update-branch` recusa por conflito de CONTEÚDO (#376 Nível 2 —
    enfileira o motor p/ resolver); None = só conta a tentativa (Nível 1). Devolve os mergeados."""
    if not enabled:
        return []
    merged_now: list[int] = []
    for repo in repos:
        prs = await github.list_open_prs(repo)
        if not isinstance(prs, Ok):
            continue
        for number, _sha, _author in prs.value:
            st = await store.get_pr_state(tenant, repo, number)
            if st is None or not st.approved:
                continue  # só toca PR que o fleet aprovou (o gate do auto-merge)
            is_merged = await github.pr_merged(repo, number)
            if isinstance(is_merged, Err):
                continue  # não confirmei se já mergeou → NÃO tenta mergear de novo (#382 m8)
            merged = is_merged.value
            ms = await github.pr_mergeable_state(repo, number)
            state_str = ms.value if isinstance(ms, Ok) else "unknown"
            action = should_automerge(
                st, mergeable_state=state_str, merged=merged, max_tries=max_tries
            )
            if action == "merge":
                res = await github.merge_pr(repo, number)
                if isinstance(res, Ok) and res.value:
                    merged_now.append(number)
                    _log.info("auto-merge: #%s (%s) MERGEADO (aprovado + clean)", number, repo)
                else:
                    err = res.error.message if isinstance(res, Err) else "recusado"
                    await store.set_pr_state(
                        tenant, repo, number,
                        dataclasses.replace(st, merge_tries=st.merge_tries + 1),
                    )
                    _log.warning(
                        "auto-merge: #%s falhou (tent %d/%d): %s",
                        number, st.merge_tries + 1, max_tries, err,
                    )
            elif action == "update":
                # fila de PRs (#374): branch ficou atrás da base (outro PR mergeou) → atualiza a
                # branch (merge da base). GitHub resolve só-behind/conflito trivial; a CI re-roda,
                # e o próximo tick mergeia quando CLEAN. Conflito de CONTEÚDO real (422) conta tent.
                # → escala após N (Nível 2 — motor resolve os marcadores — fica p/ outra fatia).
                upd = await github.update_pr_branch(repo, number)
                if isinstance(upd, Ok) and upd.value == "updated":
                    _log.info("auto-merge: #%s (%s) branch atualizada (fila)", number, repo)
                elif isinstance(upd, Ok) and upd.value == "conflict" and on_conflict is not None:
                    # Nível 2 (#376): conflito de CONTEÚDO → enfileira o motor p/ resolver (com
                    # review). NÃO conta tentativa enquanto a resolução está em curso (senão escala
                    # falso a cada tick, #382) — o próprio conflict run escala se o motor falhar.
                    pending = await on_conflict(repo, number)
                    if not pending:  # não há como resolver agora → aí sim conta (rumo à escalada)
                        await store.set_pr_state(
                            tenant, repo, number,
                            dataclasses.replace(st, merge_tries=st.merge_tries + 1),
                        )
                    _log.info("auto-merge: #%s conflito → motor resolve (Nível 2); pending=%s",
                              number, pending)
                else:
                    reason = (
                        "conflito de conteúdo" if isinstance(upd, Ok) and upd.value == "conflict"
                        else (upd.error.message if isinstance(upd, Err) else "falha")
                    )
                    await store.set_pr_state(
                        tenant, repo, number,
                        dataclasses.replace(st, merge_tries=st.merge_tries + 1),
                    )
                    _log.warning(
                        "auto-merge: #%s update-branch falhou (tent %d/%d): %s",
                        number, st.merge_tries + 1, max_tries, reason,
                    )
            elif action == "escalate":
                # ESCALA ALTA (uma vez): comenta no PR + loga; zera `approved` p/ não re-escalar
                # todo tick (o humano assume daqui). Fim do encalhe mudo.
                await github.comment_pr(
                    repo, number,
                    f"⚠️ **auto-merge falhou {st.merge_tries}x — merge manual necessário.** "
                    "Review aprovou, mas o PR não conclui o merge (branch protegida/conflito/CI?). "
                    "Confira e mergeie à mão.",
                )
                await store.set_pr_state(
                    tenant, repo, number, dataclasses.replace(st, approved=False)
                )
                if on_escalate is not None:  # notifica o humano ATIVAMENTE (#384) — não só comenta
                    await on_escalate(repo, number, st.merge_tries)
                _log.error(
                    "auto-merge: #%s (%s) ESCALADO p/ humano após %d falhas",
                    number, repo, st.merge_tries,
                )
    return merged_now
