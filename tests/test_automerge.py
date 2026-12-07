"""Auto-merge RESILIENTE (#370): decisão pura + laço que re-tenta e escala em vez de encalhar.

Guarda contra a regressão do #515: PR aprovado + CI verde + CLEAN que NUNCA mergeava (one-shot que
corria com a CI e desistia no 405). Aqui o laço mergeia quando CLEAN, re-tenta, e escala após N.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

from roboto.app.automerge import process_automerge_tick, should_automerge
from roboto.orchestrator.model import Error, PrState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result

_T = datetime(2026, 12, 6, tzinfo=UTC)


def _approved(tries: int = 0) -> PrState:
    return PrState(last_seen_sha="abc", last_activity_at=_T, reviewed_sha="abc",
                   approved=True, merge_tries=tries)


# --- decisão pura ---


def test_should_automerge_merge_quando_aprovado_e_clean() -> None:
    assert should_automerge(_approved(), mergeable_state="clean", merged=False) == "merge"


def test_should_automerge_wait_quando_nao_clean() -> None:
    # o caso #515: aprovado mas CI ainda rodando (unstable) → espera, NÃO desiste
    assert should_automerge(_approved(), mergeable_state="unstable", merged=False) == "wait"
    assert should_automerge(_approved(), mergeable_state="unknown", merged=False) == "wait"


def test_should_automerge_skip_quando_nao_aprovado_ou_mergeado() -> None:
    assert should_automerge(None, mergeable_state="clean", merged=False) == "skip"
    nao = dataclasses.replace(_approved(), approved=False)
    assert should_automerge(nao, mergeable_state="clean", merged=False) == "skip"
    assert should_automerge(_approved(), mergeable_state="clean", merged=True) == "skip"


def test_should_automerge_escalate_apos_n_falhas() -> None:
    assert should_automerge(_approved(tries=5), mergeable_state="clean", merged=False) == "escalate"


def test_should_automerge_update_quando_behind_ou_dirty() -> None:
    # fila de PRs (#374): outro PR mergeou → branch ficou atrás → atualiza, não espera eternamente
    assert should_automerge(_approved(), mergeable_state="behind", merged=False) == "update"
    assert should_automerge(_approved(), mergeable_state="dirty", merged=False) == "update"
    assert should_automerge(_approved(), mergeable_state="blocked", merged=False) == "update"


# --- laço com fake github + InMemoryStore ---


class _Gh:
    def __init__(
        self, *, mstate: str, merged: bool = False, merge_ok: bool = True, update: str = "updated"
    ) -> None:
        self._mstate = mstate
        self._merged = merged
        self._merge_ok = merge_ok
        self._update = update
        self.merged_calls: list[int] = []
        self.update_calls: list[int] = []
        self.comments: list[tuple[int, str]] = []

    async def list_open_prs(self, repo: str) -> Result[list[tuple[int, str, str]], Error]:
        return Ok([(515, "abc", "fleet")])

    async def pr_merged(self, repo: str, number: int) -> Result[bool, Error]:
        return Ok(self._merged)

    async def pr_mergeable_state(self, repo: str, number: int) -> Result[str, Error]:
        return Ok(self._mstate)

    async def merge_pr(self, repo: str, number: int) -> Result[bool, Error]:
        self.merged_calls.append(number)
        return Ok(True) if self._merge_ok else Err(Error("github", "405 not mergeable"))

    async def update_pr_branch(self, repo: str, number: int) -> Result[str, Error]:
        self.update_calls.append(number)
        return Ok(self._update)

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]:
        self.comments.append((number, body))
        return Ok(None)


async def _seed(store: InMemoryStore, st: PrState) -> None:
    await store.set_pr_state("acme", "o/r", 515, st)


async def test_tick_mergeia_aprovado_clean() -> None:
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="clean")
    merged = await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    assert merged == [515] and gh.merged_calls == [515]


async def test_tick_espera_quando_ci_pendente_nao_merge() -> None:
    # #515: aprovado mas unstable → NÃO mergeia, NÃO escala, NÃO perde o approved (re-tenta depois)
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="unstable")
    merged = await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    assert merged == [] and gh.merged_calls == []
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.approved is True  # segue aprovado → próximo tick tenta de novo


async def test_tick_nao_toca_pr_nao_aprovado() -> None:
    store = InMemoryStore()
    await _seed(store, dataclasses.replace(_approved(), approved=False))
    gh = _Gh(mstate="clean")
    merged = await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    assert merged == [] and gh.merged_calls == []


async def test_tick_incrementa_tries_quando_merge_falha() -> None:
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="clean", merge_ok=False)
    await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.merge_tries == 1  # falhou → conta a tentativa


async def test_tick_escala_apos_n_e_para() -> None:
    store = InMemoryStore()
    await _seed(store, _approved(tries=5))
    gh = _Gh(mstate="clean")
    notificados: list[tuple[str, int, int]] = []

    async def _on_esc(repo: str, number: int, tries: int) -> None:
        notificados.append((repo, number, tries))

    await process_automerge_tick(
        gh, store, tenant="acme", repos=["o/r"], enabled=True, on_escalate=_on_esc
    )
    assert gh.merged_calls == []  # não tenta mergear
    assert len(gh.comments) == 1 and "manual" in gh.comments[0][1]  # comentou a escalada
    assert notificados == [("o/r", 515, 5)]  # #384: NOTIFICOU o humano ativamente (não só comentou)
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.approved is False  # zerou → não re-escala todo tick


async def test_tick_atualiza_branch_quando_behind() -> None:
    # #374: PR aprovado mas behind (outro PR mergeou) → chama update_pr_branch, NÃO mergeia ainda
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="behind", update="updated")
    merged = await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    assert merged == [] and gh.update_calls == [515] and gh.merged_calls == []
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.approved is True  # segue aprovado → tick seguinte mergeia


async def test_tick_conflito_real_conta_tentativa() -> None:
    # update-branch deu 422 (conflito de conteúdo) → conta a tentativa (escala após N)
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="dirty", update="conflict")
    await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=True)
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.merge_tries == 1 and gh.merged_calls == []


async def test_tick_conflito_chama_on_conflict_nivel2() -> None:
    # #376: update-branch deu conflito E há hook (Nível 2) → enfileira o motor (on_conflict).
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="dirty", update="conflict")
    enfileirados: list[tuple[str, int]] = []

    async def _hook(repo: str, number: int) -> bool:
        enfileirados.append((repo, number))
        return True  # resolução pendente/em-curso

    await process_automerge_tick(
        gh, store, tenant="acme", repos=["o/r"], enabled=True, on_conflict=_hook
    )
    assert enfileirados == [("o/r", 515)]


async def test_tick_conflito_pendente_nao_escala_falso() -> None:
    # #382: enquanto a resolução está em curso (hook retorna True), NÃO conta merge_tries — senão
    # escalaria falso a cada tick (~7min) mesmo com o motor trabalhando.
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="dirty", update="conflict")

    async def _hook(repo: str, number: int) -> bool:
        return True

    for _ in range(10):  # 10 ticks seguidos com conflito pendente
        await process_automerge_tick(
            gh, store, tenant="acme", repos=["o/r"], enabled=True, on_conflict=_hook
        )
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.merge_tries == 0  # nunca contou → nunca escala falso


async def test_tick_conflito_sem_resolucao_conta_e_escala() -> None:
    # hook retorna False (não dá p/ resolver agora) → aí sim conta a tentativa (rumo à escalada)
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="dirty", update="conflict")

    async def _hook(repo: str, number: int) -> bool:
        return False

    await process_automerge_tick(
        gh, store, tenant="acme", repos=["o/r"], enabled=True, on_conflict=_hook
    )
    st = await store.get_pr_state("acme", "o/r", 515)
    assert st is not None and st.merge_tries == 1


async def test_tick_off_e_noop() -> None:
    store = InMemoryStore()
    await _seed(store, _approved())
    gh = _Gh(mstate="clean")
    merged = await process_automerge_tick(gh, store, tenant="acme", repos=["o/r"], enabled=False)
    assert merged == [] and gh.merged_calls == []
