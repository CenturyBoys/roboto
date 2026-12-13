"""Política de RETENÇÃO de dados: o `session_event` cresce sem teto (cada mensagem/
tool-call vira linha). Em vez de apagar às cegas por tempo, poda só o que já virou registro durável:

- Issue ABERTA ou evento recente (≤ ``retention_days``) → mantém TUDO (o thread vivo, o resume).
- Issue FECHADA/mergeada + evento antigo → **zera o texto** dos eventos (mantém kind/tool/at — o
  esqueleto da thread: fases e contagem de ações), porque o trabalho já virou PR/commit (o registro
  real). Determinístico, num tick periódico; o estado da issue vem do GitHub (``get_issue_state``).

Puro/injetável (o tick recebe github + store; testável sem rede)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol

from roboto.issues.port import IssueId
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import Store
from roboto.result import Ok, Result


class _IssueStateReader(Protocol):
    # porta de issue (Trilha P): estado bruto (open|closed) por id canônico.
    async def get_issue_state(self, id: IssueId) -> Result[str, Error]: ...


async def process_retention_tick(
    provider: _IssueStateReader,
    store: Store,
    *,
    tenant: str,
    repos: Iterable[str],
    now: datetime,
    retention_days: int,
) -> list[tuple[str, str, int]]:
    """Poda o texto dos ``session_event`` antigos de issues FECHADAS. ``retention_days<=0``=off
    (nada é podado). Devolve [(repo, issue_id, nº podados)] p/ log. Issue aberta / evento recente é
    preservada; só fecha o que já é histórico (issue closed) e velho (< corte)."""
    if retention_days <= 0:
        return []
    before = now - timedelta(days=retention_days)
    alvo = set(repos)
    acoes: list[tuple[str, str, int]] = []
    for repo, issue_id in await store.issues_with_prunable_text(tenant, before):
        if alvo and repo not in alvo:
            continue
        if not issue_id.isdigit():  # issue não-numérica (chat solto) → não dá p/ checar estado
            continue
        st = await provider.get_issue_state(IssueId.github(repo, int(issue_id)))
        if not isinstance(st, Ok) or st.value != "closed":
            continue  # issue ABERTA (ou erro ao checar) → preserva o thread
        podados = await store.prune_event_text(tenant, repo, issue_id, before)
        if podados:
            acoes.append((repo, issue_id, podados))
    return acoes
