"""P2 (#448) — fábrica de provedor de issue + CompositeForge.

Garante que o seletor por config resolve os objetos certos:
- ``github`` → ``GithubIssueProvider``/``GithubForge`` (EXATAMENTE os de hoje);
- ``native`` → ``NativeIssueProvider``/``CompositeForge``;
- e que no ``CompositeForge`` uma operação de ISSUE bate no store nativo (pg em memória) enquanto
  uma de PR bate no lado GitHub (issue⊥PR, §8.7). SaaS/desconhecido falham-rápido (``ValueError``).
Sem rede e sem Postgres.
"""

from __future__ import annotations

import pytest

from roboto.config import IssueProvidersConfig
from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.factory import (
    CompositeForge,
    GitlabConfig,
    build_forge,
    build_issue_provider,
    build_pr_provider,
    configured_forges,
    configured_issue_providers,
)
from roboto.issues.github_provider import GithubForge, GithubIssueProvider, GithubPrProvider
from roboto.issues.gitlab_forge import GitlabForge
from roboto.issues.jira_provider import DEFAULT_STATUS_MAP as JIRA_DEFAULT_STATUS_MAP
from roboto.issues.jira_provider import JiraIssueProvider
from roboto.issues.monday_provider import DEFAULT_STATUS_MAP as MONDAY_DEFAULT_STATUS_MAP
from roboto.issues.monday_provider import MondayIssueProvider
from roboto.issues.native_provider import NativeIssueProvider
from roboto.issues.native_store import InMemoryNativeIssueStore
from roboto.issues.port import PrId, Provider, PrRef, StatusCanonico
from roboto.issues.trello_provider import TrelloIssueProvider
from roboto.result import Ok, Result

TENANT = "acme"
REPO = "org/app"


class FakeGithubClient:
    """Fake duck-typed do ``GithubAppClient`` para issue E PR — grava as chamadas de PR."""

    def __init__(self) -> None:
        self.pr_calls: list[tuple[str, tuple[object, ...]]] = []

    async def open_pr(
        self, repo: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[GithubIssueRef, object]:
        self.pr_calls.append(("open_pr", (repo, title, head, base)))
        return Ok(GithubIssueRef(repo=repo, number=42, url=f"https://x/{repo}/42"))


def _kwargs(client: FakeGithubClient, store: InMemoryNativeIssueStore) -> dict[str, object]:
    return {"github_client": client, "native_store": store, "tenant": TENANT}


def test_github_builds_concrete_github_objects() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    provider = build_issue_provider("github", **_kwargs(client, store))  # type: ignore[arg-type]
    forge = build_forge("github", **_kwargs(client, store))  # type: ignore[arg-type]
    assert isinstance(provider, GithubIssueProvider)
    assert isinstance(forge, GithubForge)  # EXATAMENTE o objeto de hoje
    assert forge.provider == Provider.GITHUB


def test_native_builds_native_and_composite() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    provider = build_issue_provider("native", **_kwargs(client, store))  # type: ignore[arg-type]
    forge = build_forge("native", **_kwargs(client, store))  # type: ignore[arg-type]
    assert isinstance(provider, NativeIssueProvider)
    assert isinstance(forge, CompositeForge)
    assert forge.provider == Provider.NATIVE  # identidade = backend de issue


@pytest.mark.asyncio
async def test_composite_issue_hits_native_pr_hits_github() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    forge = build_forge("native", **_kwargs(client, store))  # type: ignore[arg-type]

    # ISSUE → store nativo: cria e relê, sem tocar no cliente GitHub.
    created = await forge.create_issue(REPO, "T", "B")
    assert isinstance(created, Ok)
    assert created.value.id.provider == Provider.NATIVE
    reread = await forge.get_issue(created.value.id)
    assert isinstance(reread, Ok) and reread.value.title == "T"
    assert client.pr_calls == []  # nenhuma op de issue vazou pro GitHub

    # PR → lado GitHub: a chamada bate no cliente fake.
    opened = await forge.open_pr(REPO, title="PR", body="b", head="feat/x")
    assert isinstance(opened, Ok)
    assert isinstance(opened.value, PrRef)
    assert opened.value.id == PrId.github(REPO, 42)
    assert client.pr_calls == [("open_pr", (REPO, "PR", "feat/x", "main"))]


def test_composite_wraps_given_providers_directly() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    issues = NativeIssueProvider(store, tenant=TENANT)
    prs = GithubPrProvider(client)  # type: ignore[arg-type]
    forge = CompositeForge(issues, prs)
    assert forge._issues is issues and forge._prs is prs


# credenciais SaaS completas (plausíveis, sem segredo real) p/ exercitar o caminho configurado.
_SAAS_FULL = IssueProvidersConfig(
    jira_base_url="https://x.atlassian.net",
    jira_email="e@x.com",
    jira_api_token="t",
    monday_api_token="t",
    trello_key="k",
    trello_token="t",
)


def test_jira_builds_provider_with_creds() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(jira_base_url="x", jira_email="e", jira_api_token="t")
    provider = build_issue_provider(
        "jira", **_kwargs(client, store), saas=saas  # type: ignore[arg-type]
    )
    assert isinstance(provider, JiraIssueProvider)
    # no forge, issue = Jira, PR = GitHub (CompositeForge, §8.7).
    forge = build_forge("jira", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(forge, CompositeForge)
    assert forge.provider == Provider.JIRA


def test_monday_and_trello_build_with_creds() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    monday = build_issue_provider(
        "monday", **_kwargs(client, store), saas=_SAAS_FULL  # type: ignore[arg-type]
    )
    trello = build_issue_provider(
        "trello", **_kwargs(client, store), saas=_SAAS_FULL  # type: ignore[arg-type]
    )
    assert isinstance(monday, MondayIssueProvider)
    assert isinstance(trello, TrelloIssueProvider)


def test_saas_without_creds_fails_fast_naming_env_vars() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    # jira sem credencial → ValueError nomeando as 3 env vars (idem forge).
    with pytest.raises(ValueError, match="JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN"):
        build_issue_provider("jira", **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN"):
        build_forge("jira", **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="MONDAY_API_TOKEN"):
        build_issue_provider("monday", **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="TRELLO_KEY, TRELLO_TOKEN"):
        build_issue_provider("trello", **_kwargs(client, store))  # type: ignore[arg-type]


def test_configured_issue_providers_lists_github_native_plus_configured_saas() -> None:
    # vazio = só github/native (default — comportamento de hoje).
    assert configured_issue_providers(None) == ["github", "native"]
    assert configured_issue_providers(IssueProvidersConfig()) == ["github", "native"]
    # só monday configurado → ordem github, native, depois o SaaS com credencial.
    assert configured_issue_providers(IssueProvidersConfig(monday_api_token="t")) == [
        "github",
        "native",
        "monday",
    ]
    # todos configurados → os 5.
    assert configured_issue_providers(_SAAS_FULL) == [
        "github",
        "native",
        "jira",
        "monday",
        "trello",
    ]


# --- Trilha Q (#456): eixo do code forge (PR/CI) selecionável por ROBOTO_FORGE -------------------

_GITLAB_CFG = GitlabConfig(token="glpat-xxx", host="https://gitlab.example.com")


def test_build_forge_github_github_is_byte_identical_githubforge() -> None:
    # INVARIANTE: issue=github E forge=github → GithubForge (EXATAMENTE o objeto de hoje), nunca
    # CompositeForge. É o caminho que a suíte inteira exercita por default.
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    forge = build_forge("github", forge="github", **_kwargs(client, store))  # type: ignore[arg-type]
    assert isinstance(forge, GithubForge)
    assert not isinstance(forge, CompositeForge)
    # o default de `forge` é "github" → omiti-lo dá o MESMO objeto byte-idêntico.
    assert isinstance(build_forge("github", **_kwargs(client, store)), GithubForge)  # type: ignore[arg-type]


def test_build_pr_provider_github_is_todays_object() -> None:
    client = FakeGithubClient()
    prs = build_pr_provider("github", github_client=client)  # type: ignore[arg-type]
    assert isinstance(prs, GithubPrProvider)
    assert prs.provider == Provider.GITHUB


def test_build_pr_provider_gitlab_with_creds_builds_gitlabforge() -> None:
    client = FakeGithubClient()
    prs = build_pr_provider(
        "gitlab", github_client=client, gitlab=_GITLAB_CFG  # type: ignore[arg-type]
    )
    assert isinstance(prs, GitlabForge)
    assert prs.provider == "gitlab"


def test_build_pr_provider_gitlab_without_creds_fails_fast_naming_env_vars() -> None:
    client = FakeGithubClient()
    with pytest.raises(ValueError, match="GITLAB_TOKEN/GITLAB_HOST"):
        build_pr_provider("gitlab", github_client=client, gitlab=None)  # type: ignore[arg-type]
    # cfg presente mas SEM token = ainda sem credencial → falha-rápido.
    with pytest.raises(ValueError, match="GITLAB_TOKEN/GITLAB_HOST"):
        build_pr_provider(
            "gitlab", github_client=client, gitlab=GitlabConfig()  # type: ignore[arg-type]
        )


def test_build_pr_provider_unknown_forge_fails_fast_listing_valids() -> None:
    client = FakeGithubClient()
    with pytest.raises(ValueError, match="github, gitlab"):
        build_pr_provider("bitbucket", github_client=client)  # type: ignore[arg-type]


async def test_build_forge_gitlab_routes_pr_to_gitlab_issue_to_github() -> None:
    # issue=github + forge=gitlab → CompositeForge: issue no GithubIssueProvider, PR no GitlabForge.
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    forge = build_forge(
        "github", forge="gitlab", gitlab=_GITLAB_CFG, **_kwargs(client, store)  # type: ignore[arg-type]
    )
    assert isinstance(forge, CompositeForge)
    assert isinstance(forge._prs, GitlabForge)  # o lado PR é GitLab
    assert isinstance(forge._issues, GithubIssueProvider)  # o lado issue segue GitHub


def test_configured_forges_lists_github_plus_gitlab_when_creds_present() -> None:
    client = FakeGithubClient()
    # sem credencial GitLab → só github (default, byte-idêntico).
    assert configured_forges(client) == ["github"]  # type: ignore[arg-type]
    assert configured_forges(client, None) == ["github"]  # type: ignore[arg-type]
    assert configured_forges(client, GitlabConfig()) == ["github"]  # type: ignore[arg-type]
    # token presente → gitlab entra.
    assert configured_forges(client, _GITLAB_CFG) == ["github", "gitlab"]  # type: ignore[arg-type]


# --- RF3: de→para de status + colunas Monday configuráveis por env --------------------------------


def test_jira_status_map_override_flows_to_adapter() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(
        jira_base_url="x", jira_email="e", jira_api_token="t",
        jira_status_map={"Em andamento": "in-progress"},
    )
    provider = build_issue_provider("jira", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(provider, JiraIssueProvider)
    # o override chega ao adapter: o nome nativo do board mapeia para o slug canônico.
    assert provider._status_map["Em andamento"] == StatusCanonico.IN_PROGRESS


def test_empty_status_map_keeps_adapter_default() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(jira_base_url="x", jira_email="e", jira_api_token="t")
    provider = build_issue_provider("jira", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(provider, JiraIssueProvider)
    # sem override → o adapter mantém seu DEFAULT_STATUS_MAP (caminho de hoje, byte-a-byte).
    assert provider._status_map == dict(JIRA_DEFAULT_STATUS_MAP)


def test_invalid_slug_fails_fast_naming_valid_slugs() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(
        jira_base_url="x", jira_email="e", jira_api_token="t",
        jira_status_map={"X": "nope"},
    )
    with pytest.raises(ValueError, match="StatusCanonico") as exc:
        build_issue_provider("jira", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    # nomeia os slugs válidos (ao menos um canônico conhecido aparece).
    assert "in-progress" in str(exc.value)


def test_monday_column_and_status_overrides_flow_to_adapter() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(
        monday_api_token="t",
        monday_status_map={"Em andamento": "in-progress"},
        monday_status_column="status5",
        monday_body_column="long_text_3",
    )
    provider = build_issue_provider("monday", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(provider, MondayIssueProvider)
    assert provider._status_map["Em andamento"] == StatusCanonico.IN_PROGRESS
    assert provider._status_column_id == "status5"  # override aplicado
    assert provider._body_column_id == "long_text_3"
    # colunas NÃO sobrescritas mantêm o default do adapter.
    assert provider._labels_column_id == "tags"
    assert provider._people_column_id == "person"


def test_monday_empty_config_keeps_all_defaults() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(monday_api_token="t")
    provider = build_issue_provider("monday", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(provider, MondayIssueProvider)
    assert provider._status_map == dict(MONDAY_DEFAULT_STATUS_MAP)
    assert provider._status_column_id == "status"
    assert provider._labels_column_id == "tags"
    assert provider._people_column_id == "person"
    assert provider._body_column_id == "long_text"


def test_trello_status_map_override_flows_to_adapter() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    saas = IssueProvidersConfig(
        trello_key="k", trello_token="t",
        trello_status_map={"Fazendo": "in-progress"},
    )
    provider = build_issue_provider("trello", **_kwargs(client, store), saas=saas)  # type: ignore[arg-type]
    assert isinstance(provider, TrelloIssueProvider)
    assert provider._status_map["Fazendo"] == StatusCanonico.IN_PROGRESS


def test_unknown_fails_fast() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    with pytest.raises(ValueError, match="inválido"):
        build_issue_provider("xpto", **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="inválido"):
        build_forge("xpto", **_kwargs(client, store))  # type: ignore[arg-type]
