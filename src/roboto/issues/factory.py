"""Fábrica dos provedores de issue por configuração (Trilha P, P2 #448).

Resolve, a partir do nome do backend (``config.issue_provider``), QUAL ``IssueProvider`` e qual
``Forge`` o daemon usa — sem o ``runtime`` conhecer os adapters concretos. O default é ``github``
(comportamento de hoje, byte-a-byte). SaaS (Jira/Monday/Trello) montam o cliente httpx real a partir
das credenciais em ``IssueProvidersConfig``; se o provedor escolhido NÃO tem credencial, a fábrica
FALHA RÁPIDO no boot (``ValueError`` nomeando as env vars), nunca cai calada no GitHub.

Ortogonalidade issue⊥PR (§8.7): o ``NativeIssueProvider`` implementa SÓ ``IssueProvider`` — PRs/CI
pertencem ao code forge (GitHub). Por isso, no modo ``native``, o ``Forge`` é o ``CompositeForge``:
issues vão pro provedor nativo, mas os PRs continuam no ``GithubPrProvider``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from roboto.config import IssueProvidersConfig
from roboto.github.app import GithubAppClient
from roboto.issues.github_provider import (
    GithubForge,
    GithubIssueProvider,
    GithubPrProvider,
)
from roboto.issues.jira_provider import JiraHttpClient, JiraIssueProvider
from roboto.issues.monday_provider import MondayHttpClient, MondayIssueProvider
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
from roboto.issues.trello_provider import TrelloHttpClient, TrelloIssueProvider
from roboto.orchestrator.model import Error
from roboto.result import Result

# backends SaaS: adapter + cliente httpx real prontos; exigem credenciais (IssueProvidersConfig).
_SAAS: frozenset[str] = frozenset({"jira", "monday", "trello"})
_VALIDOS = ("github", "native", "jira", "monday", "trello")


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
    """Falha-rápido p/ backend desconhecido. Levanta ``ValueError`` — é erro de CONFIGURAÇÃO no boot
    (não um ``Result`` de fluxo), então barrar o start é o certo."""
    raise ValueError(
        f"ROBOTO_ISSUE_PROVIDER inválido: {name!r}. Válidos: {', '.join(_VALIDOS)}."
    )


def _to_status_map(raw: Mapping[str, str]) -> dict[str, StatusCanonico] | None:
    """Converte o de→para de status vindo da config (``nome-nativo → slug``, strings) para o dict
    que o adapter aceita (``nome-nativo → StatusCanonico``). Vazio → ``None`` (o adapter mantém o
    DEFAULT dele — caminho de hoje intocado). Slug desconhecido → ``ValueError`` nomeando os válidos
    (falha-rápido no boot, como o resto da fábrica)."""
    if not raw:
        return None
    out: dict[str, StatusCanonico] = {}
    for native, slug in raw.items():
        try:
            out[native] = StatusCanonico(slug)
        except ValueError as exc:
            validos = ", ".join(s.value for s in StatusCanonico)
            raise ValueError(
                f"status_map inválido: {slug!r} não é um StatusCanonico (válidos: {validos})"
            ) from exc
    return out


def _monday_kwargs(saas: IssueProvidersConfig) -> dict[str, Any]:
    """kwargs do ``MondayIssueProvider`` a partir da config: SEMPRE ``status_map`` (``None`` =
    default do adapter) e SÓ os ids de coluna que foram sobrescritos (vazio = omite → o adapter
    aplica o default dele). Não cravamos o default aqui (fica num lugar só: o adapter)."""
    kwargs: dict[str, Any] = {"status_map": _to_status_map(saas.monday_status_map)}
    if saas.monday_status_column:
        kwargs["status_column_id"] = saas.monday_status_column
    if saas.monday_labels_column:
        kwargs["labels_column_id"] = saas.monday_labels_column
    if saas.monday_people_column:
        kwargs["people_column_id"] = saas.monday_people_column
    if saas.monday_body_column:
        kwargs["body_column_id"] = saas.monday_body_column
    return kwargs


def _build_saas_provider(name: str, saas: IssueProvidersConfig | None) -> IssueProvider:
    """Monta o ``IssueProvider`` SaaS ``name`` a partir das credenciais de ``saas``. Credencial
    ausente → ``ValueError`` nomeando as env vars (falha-rápido no boot). Compartilhado por
    ``build_issue_provider`` e ``build_forge`` para não duplicar a checagem de credenciais."""
    creds = saas or IssueProvidersConfig()
    if name == "jira":
        if not (creds.jira_base_url and creds.jira_email and creds.jira_api_token):
            raise ValueError(
                "origem 'jira' sem credenciais: defina JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN"
            )
        return JiraIssueProvider(
            JiraHttpClient(creds.jira_base_url, creds.jira_email, creds.jira_api_token),
            status_map=_to_status_map(creds.jira_status_map),
        )
    if name == "monday":
        if not creds.monday_api_token:
            raise ValueError("origem 'monday' sem credenciais: defina MONDAY_API_TOKEN")
        return MondayIssueProvider(
            MondayHttpClient(creds.monday_api_token), **_monday_kwargs(creds)
        )
    if name == "trello":
        if not (creds.trello_key and creds.trello_token):
            raise ValueError("origem 'trello' sem credenciais: defina TRELLO_KEY, TRELLO_TOKEN")
        return TrelloIssueProvider(
            TrelloHttpClient(creds.trello_key, creds.trello_token),
            status_map=_to_status_map(creds.trello_status_map),
        )
    _reject(name)
    raise AssertionError  # inatingível: _reject sempre levanta


def configured_issue_providers(saas: IssueProvidersConfig | None) -> list[str]:
    """Backends SELECIONÁVEIS AGORA (credencial presente). ``github``/``native`` sempre; cada SaaS
    só entra se tiver as credenciais completas. É o que o cockpit usa p/ habilitar/desabilitar as
    opções (ordem: github, native, depois os SaaS configurados)."""
    creds = saas or IssueProvidersConfig()
    out = ["github", "native"]
    if creds.jira_base_url and creds.jira_email and creds.jira_api_token:
        out.append("jira")
    if creds.monday_api_token:
        out.append("monday")
    if creds.trello_key and creds.trello_token:
        out.append("trello")
    return out


def build_issue_provider(
    name: str,
    *,
    github_client: GithubAppClient,
    native_store: NativeIssueStore,
    tenant: str,
    mirror: IssueMirror | None = None,
    saas: IssueProvidersConfig | None = None,
) -> IssueProvider:
    """``IssueProvider`` do backend ``name``. ``github`` = adapter de hoje; ``native`` = pg +
    espelho; SaaS = cliente httpx real a partir de ``saas`` (credenciais). Desconhecido ou SaaS sem
    credencial → ``ValueError`` (falha-rápido no boot)."""
    if name == "github":
        return GithubIssueProvider(github_client)
    if name == "native":
        return NativeIssueProvider(native_store, tenant=tenant, mirror=mirror)
    if name in _SAAS:
        return _build_saas_provider(name, saas)
    _reject(name)
    raise AssertionError  # inatingível: _reject sempre levanta


def build_forge(
    name: str,
    *,
    github_client: GithubAppClient,
    native_store: NativeIssueStore,
    tenant: str,
    mirror: IssueMirror | None = None,
    saas: IssueProvidersConfig | None = None,
) -> Forge:
    """``Forge`` (issue + PR na mesma superfície) do backend ``name``. ``github`` = ``GithubForge``
    (EXATAMENTE o objeto de hoje); ``native``/SaaS = ``CompositeForge`` (issues no provedor + PRs
    SEMPRE no GitHub, §8.7). Desconhecido ou SaaS sem credencial → ``ValueError``."""
    if name == "github":
        return GithubForge(github_client)
    if name == "native":
        return CompositeForge(
            NativeIssueProvider(native_store, tenant=tenant, mirror=mirror),
            GithubPrProvider(github_client),
        )
    if name in _SAAS:
        return CompositeForge(
            _build_saas_provider(name, saas), GithubPrProvider(github_client)
        )
    _reject(name)
    raise AssertionError  # inatingível: _reject sempre levanta
