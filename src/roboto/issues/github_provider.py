"""``GithubIssueProvider`` — adapter do GitHub para a porta ``IssueProvider`` (Trilha P, P1 #447).

Embrulha o ``GithubAppClient`` (REST + GraphQL) e traduz o modelo do GitHub (issue inteira ``#N``,
labels ``status:*``) para/deste modelo **canônico**. É o primeiro adapter da porta: a lógica
agnóstica (grafo, projeção de status, second brain) deixa de falar com o GitHub direto e passa a
falar com a porta.

Depende de um ``GithubIssueClient`` (Protocol ESTRUTURAL com só os métodos de issue que usamos) — e
não do ``GithubAppClient`` concreto — para manter o adapter desacoplado e testável com um fake.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.port import (
    Issue,
    IssueId,
    IssueLink,
    IssueRef,
    Provider,
    StatusCanonico,
    from_github_label,
    to_github_label,
)
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# tupla crua de ``list_open_issues_full`` do client: (nº, título, corpo, labels, state).
_RawIssueRow = tuple[int, str, str, list[str], str]


class GithubIssueClient(Protocol):
    """Só os métodos de issue do ``GithubAppClient`` que o adapter consome (Protocol estrutural)."""

    async def create_issue(
        self, repo: str, title: str, body: str
    ) -> Result[GithubIssueRef, Error]: ...
    async def update_issue(
        self, repo: str, number: int, *, title: str, body: str
    ) -> Result[None, Error]: ...
    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str], Error]: ...
    async def get_issue_state(self, repo: str, number: int) -> Result[str, Error]: ...
    async def get_issue_labels(self, repo: str, number: int) -> Result[list[str], Error]: ...
    async def list_open_issues_full(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[_RawIssueRow], Error]: ...
    async def native_issue_links(
        self, repo: str, numbers: list[int]
    ) -> Result[list[tuple[int, int, str]], Error]: ...
    async def set_issue_state(
        self, repo: str, number: int, state: str
    ) -> Result[None, Error]: ...
    async def set_issue_state_label(
        self, repo: str, number: int, label: str
    ) -> Result[None, Error]: ...
    async def add_label(self, repo: str, number: int, label: str) -> Result[None, Error]: ...
    async def remove_label(self, repo: str, number: int, label: str) -> Result[None, Error]: ...


def _status_from_labels(labels: Sequence[str]) -> StatusCanonico | None:
    """Primeiro ``status:*`` presente nas labels → ``StatusCanonico`` (determinístico)."""
    for label in labels:
        status = from_github_label(label)
        if status is not None:
            return status
    return None


class GithubIssueProvider:
    """Implementa ``IssueProvider`` sobre o GitHub. ``workspace`` é o ``repo`` (``org/app``)."""

    def __init__(self, client: GithubIssueClient) -> None:
        self._client = client

    @property
    def provider(self) -> str:
        return Provider.GITHUB

    def _to_issue(self, repo: str, row: _RawIssueRow) -> Issue:
        number, title, body, labels, state = row
        return Issue(
            id=IssueId.github(repo, number),
            title=title,
            body=body,
            state=state or "open",
            status=_status_from_labels(labels),
            labels=list(labels),
            url="",
        )

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        result = await self._client.list_open_issues_full(workspace, limit=limit)
        if isinstance(result, Err):
            return result
        return Ok([self._to_issue(workspace, row) for row in result.value])

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        numbers = [issue_id.number for issue_id in ids]
        result = await self._client.native_issue_links(workspace, numbers)
        if isinstance(result, Err):
            return result
        return Ok(
            [
                (IssueId.github(workspace, source), IssueId.github(workspace, target), kind)
                for source, target, kind in result.value
            ]
        )

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        result = await self._client.get_issue(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        title, body = result.value
        return Ok(Issue(id=id, title=title, body=body))

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        return await self._client.get_issue_state(id.workspace, id.number)

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        return await self._client.get_issue_labels(id.workspace, id.number)

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        result = await self._client.create_issue(workspace, title, body)
        if isinstance(result, Err):
            return result
        ref = result.value
        return Ok(IssueRef(id=IssueId.github(workspace, ref.number), url=ref.url))

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        return await self._client.update_issue(id.workspace, id.number, title=title, body=body)

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        return await self._client.set_issue_state(id.workspace, id.number, state)

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        return await self._client.set_issue_state_label(
            id.workspace, id.number, to_github_label(status)
        )

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        return await self._client.add_label(id.workspace, id.number, label)

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        return await self._client.remove_label(id.workspace, id.number, label)
