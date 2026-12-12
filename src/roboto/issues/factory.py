"""Fábrica dos provedores de issue por configuração (Trilha P, P2 #448).

Resolve, a partir do nome do backend (``config.issue_provider``), QUAL ``IssueProvider`` e qual
``Forge`` o daemon usa — sem o ``runtime`` conhecer os adapters concretos. O default é ``github``
(comportamento de hoje, byte-a-byte). SaaS (Jira/Monday/Trello) têm adapter, mas falta o cliente
httpx real (P4–P6): a fábrica FALHA RÁPIDO no boot (``ValueError``), nunca cai calada no GitHub.

Ortogonalidade issue⊥PR (§8.7): o ``NativeIssueProvider`` implementa SÓ ``IssueProvider`` — PRs/CI
pertencem ao code forge (GitHub). Por isso, no modo ``native``, o ``Forge`` é o ``CompositeForge``:
issues vão pro provedor nativo, mas os PRs continuam no ``GithubPrProvider``.
"""

from __future__ import annotations

from collections.abc import Sequence

from roboto.github.app import GithubAppClient
from roboto.issues.github_provider import (
    GithubForge,
    GithubIssueProvider,
    GithubPrProvider,
)
from roboto.issues.native_mirror import IssueMirror
from roboto.issues.native_provider import NativeIssueProvider
from roboto.issues.native_store import NativeIssueStore
from roboto.issues.port import (
    Forge,
    Issue,
    IssueId,
    IssueLink,
    IssueProvider,
    IssueRef,
    PrId,
    PrRef,
    PullRequestProvider,
    ReviewComment,
    StatusCanonico,
)
from roboto.orchestrator.model import Error
from roboto.result import Result

# backends SaaS cujo adapter existe mas falta o cliente httpx real (P4–P6).
_SAAS_PENDENTES: frozenset[str] = frozenset({"jira", "monday", "trello"})
_VALIDOS = ("github", "native")


class CompositeForge:
    """``Forge`` COMPOSTO (§8.7): métodos de ISSUE vão pro ``IssueProvider`` dado, métodos de PR/CI
    vão pro ``PullRequestProvider`` dado. Serve ao modo ``native``, em que as issues podem ser
    nativas (pg + espelho) enquanto os PRs CONTINUAM no GitHub — issue e PR são ports ortogonais, o
    provedor nativo não implementa PR. Cada método apenas delega, sem traduzir nada."""

    def __init__(self, issues: IssueProvider, prs: PullRequestProvider) -> None:
        self._issues = issues
        self._prs = prs

    @property
    def provider(self) -> str:
        # a identidade do forge composto é a do backend de ISSUE (o que muda vs. o GitHub).
        return self._issues.provider

    # --- IssueProvider (delega ao provedor de issue) ------------------------------------------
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

    # --- PullRequestProvider (delega ao code forge = GitHub) ----------------------------------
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


def _reject(name: str) -> None:
    """Falha-rápido p/ backend inválido ou SaaS ainda sem cliente real. Levanta ``ValueError`` —
    é erro de CONFIGURAÇÃO no boot (não um ``Result`` de fluxo), então barrar o start é o certo."""
    if name in _SAAS_PENDENTES:
        raise ValueError(
            f"backend de issue {name!r}: adapter existe mas falta o cliente httpx real "
            "(P4–P6, follow-up). Use 'github' ou 'native'."
        )
    raise ValueError(
        f"ROBOTO_ISSUE_PROVIDER inválido: {name!r}. Válidos: {', '.join(_VALIDOS)}."
    )


def build_issue_provider(
    name: str,
    *,
    github_client: GithubAppClient,
    native_store: NativeIssueStore,
    tenant: str,
    mirror: IssueMirror | None = None,
) -> IssueProvider:
    """``IssueProvider`` do backend ``name``. ``github`` = adapter de hoje; ``native`` = pg +
    espelho. SaaS/desconhecido → ``ValueError`` (falha-rápido no boot)."""
    if name == "github":
        return GithubIssueProvider(github_client)
    if name == "native":
        return NativeIssueProvider(native_store, tenant=tenant, mirror=mirror)
    _reject(name)
    raise AssertionError  # inatingível: _reject sempre levanta


def build_forge(
    name: str,
    *,
    github_client: GithubAppClient,
    native_store: NativeIssueStore,
    tenant: str,
    mirror: IssueMirror | None = None,
) -> Forge:
    """``Forge`` (issue + PR na mesma superfície) do backend ``name``. ``github`` = ``GithubForge``
    (EXATAMENTE o objeto de hoje); ``native`` = ``CompositeForge`` (issues nativas + PRs no GitHub,
    §8.7). SaaS/desconhecido → ``ValueError``."""
    if name == "github":
        return GithubForge(github_client)
    if name == "native":
        return CompositeForge(
            NativeIssueProvider(native_store, tenant=tenant, mirror=mirror),
            GithubPrProvider(github_client),
        )
    _reject(name)
    raise AssertionError  # inatingível: _reject sempre levanta
