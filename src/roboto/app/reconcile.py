"""Reconciliar runs em VERIFYING contra o estado real do PR (sem webhook, via polling).

Local não tem webhook do GitHub: nada avisa que o PR foi mergeado/fechado, então um run aprovado
fica preso em ``VERIFYING`` — e, como VERIFYING é ATIVO, segura o lock (tenant, issue) e conta no
WIP. Este reconciliador fecha o laço:

- PR **mergeado** → ``DONE`` (entregue).
- PR **fechado sem merge** → ``ABANDONED`` (rejeitado; libera o lock mesmo assim).
- PR ainda **aberto** → mantém ``VERIFYING`` (esperando o gate humano).

Acha o número do PR tanto de runs de **impl** (via ``execution_pr``) quanto de **correct** (que
carregam o número do PR no ``issue_id``) — o bug era o laço antigo só enxergar impl.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from roboto.issues.port import IssueId, PrId
from roboto.orchestrator.model import Error, Run, RunState
from roboto.orchestrator.store import Store
from roboto.result import Ok, Result


class _PrReader(Protocol):
    # porta de PR/CI (Trilha P §8.7). O nº de PR vem do execution_pr (impl) ou do issue_id (corr).
    async def pr_merged(self, id: PrId) -> Result[bool, Error]: ...
    # resumo dos checks que FALHARAM no head do PR ('' = nenhum/pendente) — p/ destravar o
    # correct/conflict preso em VERIFYING com CI vermelho (deadlock).
    async def check_failures(self, id: PrId) -> Result[str, Error]: ...


class _IssueStateReader(Protocol):
    # porta de issue: estado (open|closed) — no GitHub o endpoint serve issue e PR (nº em comum).
    async def get_issue_state(self, id: IssueId) -> Result[str, Error]: ...
    # fecha a issue ao detectar o merge (o "Closes #N" do GitHub não é confiável, #455).
    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]: ...


def _pr_number(run: Run, pr_num: int | None) -> int | None:
    if pr_num is not None:
        return pr_num  # impl: número do PR linkado (execution_pr)
    if run.agent == "correct" and run.issue_id.isdigit():
        return int(run.issue_id)  # correct: o issue_id É o número do PR
    return None


async def reconcile_verifying(
    store: Store, prs: _PrReader, issues: _IssueStateReader, *,
    tenant: str, now: datetime, limit: int = 100,
) -> int:
    """Fecha runs VERIFYING cujo PR já foi mergeado/fechado. Devolve quantos foram resolvidos."""
    resolved = 0
    for r in await store.list_runs(tenant, limit):
        if r.state is not RunState.VERIFYING:
            continue
        pr = await store.get_execution_pr(r.id)
        number = _pr_number(r, pr.number if pr is not None else None)
        if number is None:
            continue
        pr_id = PrId.github(r.repo, number)
        merged = await prs.pr_merged(pr_id)
        if isinstance(merged, Ok) and merged.value:
            await store.set_state(r.id, RunState.DONE, now)
            # issue-close DETERMINÍSTICO (#455): o "Closes #N" do GitHub NÃO é confiável — #625 e
            # #629 ficaram ABERTAS mesmo com o Closes no corpo (base=main). Ao detectar o merge nós
            # fechamos a issue: o humano já aprovou ao mergear (gate D7). Só pro run de IMPL (tem
            # execution_pr ⇒ issue_id é a issue REAL); correct/conflict têm issue_id = nº do PR, não
            # fecha. O erro de fechar não derruba a reconciliação (best-effort).
            if pr is not None and r.issue_id.isdigit():
                await issues.set_issue_state(IssueId.github(r.repo, int(r.issue_id)), "closed")
            # second brain (Fatia 1): registra a DECISÃO "issue implementada e mergeada" — fecha o
            # loop do ciclo (o refino/impl de relacionadas injeta via recall). Dedup por ref.
            # RF7 (Trilha P): o ref é o id CANÔNICO (gh:repo#N), não mais o `#N` nu — distingue o
            # provedor quando a issue vier de Jira/Monday/Trello/nativo.
            if r.issue_id.isdigit():
                await store.remember(
                    tenant,
                    f"Issue #{r.issue_id} implementada e mergeada no {r.repo} (PR #{number}).",
                    kind="decisão",
                    ref=IssueId.github(r.repo, r.issue_id).canonical(),
                    now=now, unique_by_ref=True,
                )
            resolved += 1
            continue
        # não mergeado: fechado sem merge também precisa sair do VERIFYING (senão trava o lock)
        st = await issues.get_issue_state(IssueId.github(r.repo, number))
        if isinstance(st, Ok) and st.value == "closed":
            await store.set_state(r.id, RunState.ABANDONED, now)
            resolved += 1
            continue
        # PR ainda ABERTO: um correct/conflict preso em VERIFYING com CI VERMELHO NUNCA sai (não
        # merge, não fecha) → segura o lock (tenant, issue) pra sempre = DEADLOCK (#614: #361 preso
        # 8h bloqueou os retries #362-364). A correção/resolução não funcionou → FAILED (libera o
        # lock; o cap do pr_poll decide se re-tenta ou escala). Impl segue no gate humano (design).
        if r.agent in ("correct", "conflict"):
            cf = await prs.check_failures(pr_id)
            if isinstance(cf, Ok) and cf.value.strip():
                await store.set_state(r.id, RunState.FAILED, now)
                resolved += 1
    return resolved
