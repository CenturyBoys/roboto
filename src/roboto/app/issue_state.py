"""Máquina de estados da issue → labels (Trilha A, #161) — PROJEÇÃO AGNÓSTICA.

O estado canônico vive no daemon (o `RunState` do run mais recente da issue). O GitHub é um
**adapter**: projetamos esse estado como uma **label** `status:*` na issue. Trocar de plataforma
(GitLab/Jira) = trocar o adapter, sem tocar o mapeamento (que é puro e determinístico).

A projeção roda num laço periódico (polling, sem webhook): lê os runs, calcula a label desejada por
issue e só chama o adapter quando MUDA (dedup em memória por processo; re-sincroniza no restart).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from roboto.issues.port import IssueId, StatusCanonico, to_github_label
from roboto.orchestrator.model import Error, Run, RunState
from roboto.orchestrator.store import Store
from roboto.result import Ok, Result

# Projeta o RunState do run mais recente no vocabulário de status CANÔNICO (Trilha P): o mapeamento
# é agnóstico de provedor; o adapter (GitHub = label `status:*`, Jira = workflow, …) traduz. A label
# `status:*` sai de `to_github_label(StatusCanonico)` — saída idêntica à de antes.
# (agent, estado) específicos primeiro; depois um genérico por estado (qualquer agente).
_BY_AGENT_STATE: dict[tuple[str, RunState], StatusCanonico] = {
    ("refine", RunState.QUEUED): StatusCanonico.IN_PROGRESS,
    ("refine", RunState.RUNNING): StatusCanonico.IN_PROGRESS,
    ("refine", RunState.DONE): StatusCanonico.TO_DO,  # refinada → pronta p/ implementar
    ("scope", RunState.QUEUED): StatusCanonico.IN_PROGRESS,
    ("scope", RunState.RUNNING): StatusCanonico.IN_PROGRESS,
    ("scope", RunState.DONE): StatusCanonico.TO_DO,
    ("impl", RunState.QUEUED): StatusCanonico.IN_PROGRESS,
    ("impl", RunState.RUNNING): StatusCanonico.IN_PROGRESS,
    ("impl", RunState.VERIFYING): StatusCanonico.IN_REVIEW,
    ("impl", RunState.DONE): StatusCanonico.DONE,
    ("correct", RunState.QUEUED): StatusCanonico.IN_REVIEW,
    ("correct", RunState.RUNNING): StatusCanonico.IN_REVIEW,
    ("correct", RunState.VERIFYING): StatusCanonico.IN_REVIEW,
    ("correct", RunState.DONE): StatusCanonico.DONE,
}
_BY_STATE: dict[RunState, StatusCanonico] = {
    # ESPERA ≠ BLOQUEIO: run em WAITING vira `status:waiting` (NÃO `status:blocked`). Senão o gate
    # recusava re-tentar a issue, que ia pra WAITING de novo → projetava blocked → loop (igual ao
    # FAILED). `status:blocked` é SÓ bloqueio real (humano/refino + graph-doctor); o projetor o
    # PRESERVA (não sobrescreve — ver set_issue_state_label). `status:waiting` não bloqueia o gate.
    RunState.WAITING: StatusCanonico.WAITING,
    # FALHA ≠ BLOQUEIO: run que falhou vira `status:failed` (NÃO `status:blocked`). Senão o dep-gate
    # recusava re-tentar a issue (que não está bloqueada por dep nenhuma) e o graph-doctor brigava
    # com o projetor — a issue se auto-travava pelo próprio erro. `status:failed` não bloqueia: o
    # driver re-despacha quando a causa some; o graph-doctor (só mexe em `status:blocked`) ignora.
    RunState.FAILED: StatusCanonico.FAILED,
}

STATUS_PREFIX = "status:"


def status_canonico(agent: str, state: RunState) -> StatusCanonico | None:
    """Status CANÔNICO (agnóstico de provedor) p/ (agente, estado) do run mais recente. None = não
    projeta. É o mapeamento puro; o adapter de cada provedor o traduz p/ o termo nativo."""
    specific = _BY_AGENT_STATE.get((agent, state))
    if specific is not None:
        return specific
    return _BY_STATE.get(state)


def issue_state_label(agent: str, state: RunState) -> str | None:
    """Label ``status:*`` do GitHub p/ (agente, estado). None = não projeta. Deriva do status
    canônico via ``to_github_label`` — saída idêntica à projeção anterior."""
    status = status_canonico(agent, state)
    return None if status is None else to_github_label(status)


class StatusProjector(Protocol):
    # projeta o StatusCanonico no termo nativo do provedor (adapter de plataforma). O
    # ``GithubIssueProvider`` atende (set_status → troca a label `status:*`, preserva as demais).
    async def set_status(
        self, id: IssueId, status: StatusCanonico
    ) -> Result[None, Error]: ...


async def project_issue_labels_tick(
    provider: StatusProjector,
    store: Store,
    *,
    tenant: str,
    now: Callable[[], datetime],
    seen: dict[tuple[str, str], str],
    default_repo: str = "",
) -> None:
    """Projeta o estado canônico (run mais recente por issue) via porta IssueProvider. O adapter
    traduz o StatusCanonico p/ o termo nativo (no GitHub, a label `status:*`)."""
    latest: dict[tuple[str, str], Run] = {}
    for r in await store.list_runs(tenant, 200):
        key = (r.repo, r.issue_id)
        if key not in latest or r.id > latest[key].id:
            latest[key] = r
    for (repo, issue), run in latest.items():
        issue_id = IssueId.parse(issue, default_repo=repo or default_repo)
        if not issue_id.is_github or not issue_id.key.isdigit():
            continue
        status = status_canonico(run.agent, run.state)
        if status is None or seen.get((repo, issue)) == status.value:
            continue
        res = await provider.set_status(issue_id, status)
        if isinstance(res, Ok):
            seen[(repo, issue)] = status.value
