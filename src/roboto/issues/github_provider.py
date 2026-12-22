"""Adapters do GitHub para as portas da Trilha P (P1 #447): ``GithubIssueProvider`` (issues) e
``GithubPrProvider`` (pull-requests/CI, D §8.7). Os dois ports são ORTOGONAIS — issues podem viver
no Jira/Monday/Trello, mas PR/CI são do code forge (GitHub). O GitHub faz ambos, então os dois
adapters embrulham o mesmo ``GithubAppClient``.

Traduzem o modelo do GitHub (issue/PR inteiros ``#N``, labels ``status:*``) para/deste modelo
**canônico** (``IssueId``/``PrId``/``StatusCanonico``). A lógica agnóstica (grafo, projeção de
status, second brain, ciclo de PR) deixa de falar com o GitHub direto e fala com as portas.

O ``GithubIssueProvider`` é tipado contra um Protocol ESTRUTURAL (``GithubIssueClient``) p/ ficar
desacoplado; o ``GithubPrProvider``, contra o ``GithubAppClient`` concreto (pega drift no mypy).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from roboto.github.app import GithubAppClient
from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.port import (
    Issue,
    IssueId,
    IssueLink,
    IssueRef,
    PrId,
    Provider,
    PrRef,
    ReviewComment,
    StatusCanonico,
    from_github_label,
    to_github_label,
)
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# tupla crua de ``list_open_issues_full`` do client: (nº, título, corpo, labels, state).
_RawIssueRow = tuple[int, str, str, list[str], str, str]  # nº, título, corpo, labels, state, author


class GithubIssueClient(Protocol):
    """Só os métodos de issue do ``GithubAppClient`` que o adapter consome (Protocol estrutural)."""

    async def create_issue(
        self, repo: str, title: str, body: str
    ) -> Result[GithubIssueRef, Error]: ...
    async def update_issue(
        self, repo: str, number: int, *, title: str, body: str
    ) -> Result[None, Error]: ...
    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str, str], Error]: ...
    async def get_issue_state(self, repo: str, number: int) -> Result[str, Error]: ...
    async def get_issue_labels(self, repo: str, number: int) -> Result[list[str], Error]: ...
    async def list_open_issues_full(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[_RawIssueRow], Error]: ...
    async def list_open_issues(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]: ...
    async def list_recent_comments(
        self, repo: str
    ) -> Result[list[tuple[int, int, str]], Error]: ...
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
    async def add_assignee(
        self, repo: str, number: int, login: str
    ) -> Result[None, Error]: ...
    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]: ...
    async def get_pr_comments(self, repo: str, number: int) -> Result[list[str], Error]: ...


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
        number, title, body, labels, state, author = row
        return Issue(
            id=IssueId.github(repo, number),
            title=title,
            body=body,
            state=state or "open",
            status=_status_from_labels(labels),
            labels=list(labels),
            url="",
            author=author,
        )

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        result = await self._client.list_open_issues_full(workspace, limit=limit)
        if isinstance(result, Err):
            return result
        return Ok([self._to_issue(workspace, row) for row in result.value])

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        return await self._client.list_open_issues(workspace, limit=limit)

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        return await self._client.list_recent_comments(workspace)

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
        title, body, author = result.value
        return Ok(Issue(id=id, title=title, body=body, author=author))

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

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        return await self._client.add_assignee(id.workspace, id.number, login)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        # o endpoint de comentários do GitHub (/issues/{n}/comments) é compartilhado issue↔PR.
        return await self._client.comment_pr(id.workspace, id.number, body)

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        return await self._client.get_pr_comments(id.workspace, id.number)


class GithubPrProvider:
    """Implementa ``PullRequestProvider`` sobre o GitHub (D §8.7). ``workspace`` é o ``repo``.
    Tipado contra o ``GithubAppClient`` concreto (pega drift de assinatura no mypy)."""

    def __init__(self, client: GithubAppClient) -> None:
        self._client = client

    @property
    def provider(self) -> str:
        return Provider.GITHUB

    async def open_pr(
        self, workspace: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[PrRef, Error]:
        result = await self._client.open_pr(
            workspace, title=title, body=body, head=head, base=base, draft=draft
        )
        if isinstance(result, Err):
            return result
        ref = result.value
        return Ok(PrRef(id=PrId.github(workspace, ref.number), url=ref.url))

    async def get_pr(self, id: PrId) -> Result[tuple[str, str], Error]:
        return await self._client.get_pr(id.workspace, id.number)

    async def get_pr_diff(self, id: PrId) -> Result[str, Error]:
        return await self._client.get_pr_diff(id.workspace, id.number)

    async def get_pr_head(self, id: PrId) -> Result[str, Error]:
        return await self._client.get_pr_head(id.workspace, id.number)

    async def comment_pr(self, id: PrId, body: str) -> Result[None, Error]:
        return await self._client.comment_pr(id.workspace, id.number, body)

    async def get_pr_comments(self, id: PrId) -> Result[list[str], Error]:
        return await self._client.get_pr_comments(id.workspace, id.number)

    async def submit_review(
        self, id: PrId, body: str, comments: list[ReviewComment]
    ) -> Result[None, Error]:
        return await self._client.submit_review(id.workspace, id.number, body, comments)

    async def add_pr_label(self, id: PrId, label: str) -> Result[None, Error]:
        return await self._client.add_pr_label(id.workspace, id.number, label)

    async def mark_pr_ready(self, id: PrId) -> Result[None, Error]:
        return await self._client.mark_pr_ready(id.workspace, id.number)

    async def find_open_pr(
        self, workspace: str, head_branch: str
    ) -> Result[PrId | None, Error]:
        result = await self._client.find_open_pr(workspace, head_branch)
        if isinstance(result, Err):
            return result
        number = result.value
        return Ok(PrId.github(workspace, number) if number is not None else None)

    async def list_open_prs_titled(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        return await self._client.list_open_prs_titled(workspace)

    async def list_open_prs(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        return await self._client.list_open_prs(workspace)

    async def checks_failed(self, workspace: str, sha: str) -> Result[bool, Error]:
        return await self._client.checks_failed(workspace, sha)

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        return await self._client.check_failures(id.workspace, id.number)

    async def pr_merged(self, id: PrId) -> Result[bool, Error]:
        return await self._client.pr_merged(id.workspace, id.number)

    async def pr_mergeable_state(self, id: PrId) -> Result[str, Error]:
        return await self._client.pr_mergeable_state(id.workspace, id.number)

    async def update_pr_branch(self, id: PrId) -> Result[str, Error]:
        return await self._client.update_pr_branch(id.workspace, id.number)

    async def merge_pr(self, id: PrId) -> Result[bool, Error]:
        return await self._client.merge_pr(id.workspace, id.number)


class GithubForge:
    """Forge GitHub COMPLETO: implementa ``IssueProvider`` E ``PullRequestProvider`` sobre o mesmo
    ``GithubAppClient`` (§8.7). Para callsites que precisam de issue + PR na mesma superfície
    (console, pr_cycle, revert). Compõe os dois adapters e delega — ``workspace`` é o ``repo``."""

    def __init__(self, client: GithubAppClient) -> None:
        self._issues = GithubIssueProvider(client)
        self._prs = GithubPrProvider(client)

    @property
    def provider(self) -> str:
        return Provider.GITHUB

    # --- IssueProvider (delega ao adapter de issue) -------------------------------------------
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        return await self._issues.list_open_issues_full(workspace, limit=limit)

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        return await self._issues.list_open_issues(workspace, limit=limit)

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        return await self._issues.list_recent_comments(workspace)

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        return await self._issues.native_issue_links(workspace, ids)

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        return await self._issues.get_issue(id)

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        return await self._issues.get_issue_state(id)

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        return await self._issues.get_issue_labels(id)

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        return await self._issues.create_issue(workspace, title, body)

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        return await self._issues.update_issue(id, title=title, body=body)

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        return await self._issues.set_issue_state(id, state)

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        return await self._issues.set_status(id, status)

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        return await self._issues.add_label(id, label)

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        return await self._issues.remove_label(id, label)

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        return await self._issues.add_assignee(id, login)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        return await self._issues.comment(id, body)

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        return await self._issues.get_comments(id)

    # --- PullRequestProvider (delega ao adapter de PR) ----------------------------------------
    async def open_pr(
        self, workspace: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[PrRef, Error]:
        return await self._prs.open_pr(
            workspace, title=title, body=body, head=head, base=base, draft=draft
        )

    async def get_pr(self, id: PrId) -> Result[tuple[str, str], Error]:
        return await self._prs.get_pr(id)

    async def get_pr_diff(self, id: PrId) -> Result[str, Error]:
        return await self._prs.get_pr_diff(id)

    async def get_pr_head(self, id: PrId) -> Result[str, Error]:
        return await self._prs.get_pr_head(id)

    async def comment_pr(self, id: PrId, body: str) -> Result[None, Error]:
        return await self._prs.comment_pr(id, body)

    async def get_pr_comments(self, id: PrId) -> Result[list[str], Error]:
        return await self._prs.get_pr_comments(id)

    async def submit_review(
        self, id: PrId, body: str, comments: list[ReviewComment]
    ) -> Result[None, Error]:
        return await self._prs.submit_review(id, body, comments)

    async def add_pr_label(self, id: PrId, label: str) -> Result[None, Error]:
        return await self._prs.add_pr_label(id, label)

    async def mark_pr_ready(self, id: PrId) -> Result[None, Error]:
        return await self._prs.mark_pr_ready(id)

    async def find_open_pr(
        self, workspace: str, head_branch: str
    ) -> Result[PrId | None, Error]:
        return await self._prs.find_open_pr(workspace, head_branch)

    async def list_open_prs_titled(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        return await self._prs.list_open_prs_titled(workspace)

    async def list_open_prs(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        return await self._prs.list_open_prs(workspace)

    async def checks_failed(self, workspace: str, sha: str) -> Result[bool, Error]:
        return await self._prs.checks_failed(workspace, sha)

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        return await self._prs.check_failures(id)

    async def pr_merged(self, id: PrId) -> Result[bool, Error]:
        return await self._prs.pr_merged(id)

    async def pr_mergeable_state(self, id: PrId) -> Result[str, Error]:
        return await self._prs.pr_mergeable_state(id)

    async def update_pr_branch(self, id: PrId) -> Result[str, Error]:
        return await self._prs.update_pr_branch(id)

    async def merge_pr(self, id: PrId) -> Result[bool, Error]:
        return await self._prs.merge_pr(id)
