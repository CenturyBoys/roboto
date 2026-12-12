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

from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.factory import CompositeForge, build_forge, build_issue_provider
from roboto.issues.github_provider import GithubForge, GithubIssueProvider, GithubPrProvider
from roboto.issues.native_provider import NativeIssueProvider
from roboto.issues.native_store import InMemoryNativeIssueStore
from roboto.issues.port import PrId, Provider, PrRef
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


@pytest.mark.parametrize("name", ["jira", "monday", "trello"])
def test_saas_fails_fast(name: str) -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    with pytest.raises(ValueError, match="httpx"):
        build_issue_provider(name, **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="httpx"):
        build_forge(name, **_kwargs(client, store))  # type: ignore[arg-type]


def test_unknown_fails_fast() -> None:
    client = FakeGithubClient()
    store = InMemoryNativeIssueStore()
    with pytest.raises(ValueError, match="inválido"):
        build_issue_provider("xpto", **_kwargs(client, store))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="inválido"):
        build_forge("xpto", **_kwargs(client, store))  # type: ignore[arg-type]
