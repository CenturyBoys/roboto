"""``NativeIssueProvider`` — ``IssueProvider`` sobre o backend NATIVO (Trilha P, P2 #448).

A issue nativa vive no Postgres (fonte da verdade operacional, ``native_store``) e é espelhada em
markdown no repo (``native_mirror``, best-effort). Este adapter traduz, por código determinístico,
entre o modelo do store (``NativeIssueRow``/``(repo, number)``) e o modelo canônico
(``Issue``/``IssueId``/``StatusCanonico``), do mesmo jeito que o ``GithubIssueProvider`` traduz o
GitHub. ``workspace`` é o ``repo``; a chave canônica é ``IssueId.native(repo, number)``.

Regra da verdade (§8.3): em TODA mutação (create/update/set_state/set_status/label/comment) o
espelho é escrito por write-through, mas o erro do espelho é IGNORADO — a operação no pg já
retornou ``Ok`` e não pode ser barrada pelo espelho.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from roboto.issues.native_mirror import IssueMirror, render_issue_md
from roboto.issues.native_store import NativeIssueRow, NativeIssueStore
from roboto.issues.port import (
    Issue,
    IssueId,
    IssueLink,
    IssueRef,
    Provider,
    StatusCanonico,
)
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# autor dos comentários postados pelo fleet no espelho/trilha.
_FLEET_AUTHOR = "roboto"


def _status_from_str(raw: str) -> StatusCanonico | None:
    """String nativa de status → ``StatusCanonico`` (None se desconhecida). Determinístico."""
    try:
        return StatusCanonico(raw)
    except ValueError:
        return None


class NativeIssueProvider:
    """Implementa ``IssueProvider`` sobre o ``NativeIssueStore`` (pg) + espelho (best-effort)."""

    def __init__(
        self,
        store: NativeIssueStore,
        *,
        tenant: str,
        mirror: IssueMirror | None = None,
    ) -> None:
        self._store = store
        self._tenant = tenant
        self._mirror = mirror

    @property
    def provider(self) -> str:
        return Provider.NATIVE

    # --- tradução store↔canônico ------------------------------------------------------------------
    def _to_issue(self, row: NativeIssueRow) -> Issue:
        return Issue(
            id=IssueId.native(row.repo, row.number),
            title=row.title,
            body=row.body,
            state=row.state or "open",
            status=_status_from_str(row.status),
            labels=list(row.labels),
            assignees=list(row.assignees),
            url=row.url,
        )

    async def _mirror_issue(self, repo: str, number: int) -> None:
        """Write-through do espelho (best-effort, §8.3): monta o md do estado atual e grava.
        Qualquer erro (store OU espelho) é ENGOLIDO — a verdade do pg já foi persistida."""
        if self._mirror is None:
            return
        issue_res = await self._store.get_issue(self._tenant, repo, number)
        if isinstance(issue_res, Err):
            return
        edges_res = await self._store.list_edges(self._tenant, repo, [number])
        comments_res = await self._store.list_comments(self._tenant, repo, number)
        issue = self._to_issue(issue_res.value)
        edges: list[IssueLink] = []
        if isinstance(edges_res, Ok):
            edges = [
                (IssueId.native(repo, src), IssueId.native(repo, tgt), kind)
                for src, tgt, kind in edges_res.value
            ]
        comments = comments_res.value if isinstance(comments_res, Ok) else []
        markdown = render_issue_md(issue, issue.labels, edges, comments)
        await self._mirror.write(repo, number, markdown)  # erro ignorado de propósito (§8.3)

    # --- leitura ----------------------------------------------------------------------------------
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        result = await self._store.list_open_issues(self._tenant, workspace, limit=limit)
        if isinstance(result, Err):
            return result
        return Ok([self._to_issue(row) for row in result.value])

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        result = await self._store.list_open_issues(self._tenant, workspace, limit=limit)
        if isinstance(result, Err):
            return result
        return Ok([(row.number, row.title) for row in result.value])

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        return await self._store.list_recent_comments(self._tenant, workspace)

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        numbers = [issue_id.number for issue_id in ids]
        result = await self._store.list_edges(self._tenant, workspace, numbers)
        if isinstance(result, Err):
            return result
        return Ok(
            [
                (IssueId.native(workspace, src), IssueId.native(workspace, tgt), kind)
                for src, tgt, kind in result.value
            ]
        )

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        result = await self._store.get_issue(self._tenant, id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok(self._to_issue(result.value))

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        result = await self._store.get_issue(self._tenant, id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok(result.value.state or "open")

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        return await self._store.list_labels(self._tenant, id.workspace, id.number)

    # --- mutação (write-through no espelho; §8.3) -------------------------------------------------
    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        result = await self._store.create_issue(
            self._tenant, workspace, title, body, datetime.now(UTC)
        )
        if isinstance(result, Err):
            return result
        number = result.value.number
        await self._mirror_issue(workspace, number)
        return Ok(IssueRef(id=IssueId.native(workspace, number)))

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        result = await self._store.update_issue(
            self._tenant, id.workspace, id.number, title=title, body=body, now=datetime.now(UTC)
        )
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        result = await self._store.set_state(
            self._tenant, id.workspace, id.number, state, datetime.now(UTC)
        )
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        result = await self._store.set_status(
            self._tenant, id.workspace, id.number, status.value, datetime.now(UTC)
        )
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        result = await self._store.add_label(self._tenant, id.workspace, id.number, label)
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        result = await self._store.remove_label(self._tenant, id.workspace, id.number, label)
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        result = await self._store.add_assignee(self._tenant, id.workspace, id.number, login)
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        result = await self._store.add_comment(
            self._tenant, id.workspace, id.number, _FLEET_AUTHOR, body, datetime.now(UTC)
        )
        if isinstance(result, Err):
            return result
        await self._mirror_issue(id.workspace, id.number)
        return Ok(None)

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        return await self._store.list_comments(self._tenant, id.workspace, id.number)

    # --- grafo nativo (mutação direta da aresta; não há no IssueProvider, mas o fleet escreve) ----
    async def add_edge(
        self, workspace: str, source: int, target: int, kind: str
    ) -> Result[None, Error]:
        """Grava uma aresta nativa no grafo (``native_issue_links`` lê direto). Espelha a origem."""
        result = await self._store.add_edge(self._tenant, workspace, source, target, kind)
        if isinstance(result, Err):
            return result
        await self._mirror_issue(workspace, source)
        return Ok(None)
