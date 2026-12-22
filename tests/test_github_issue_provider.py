"""P1 (#447) — GithubIssueProvider por trás da porta IssueProvider.

Testa a TRADUÇÃO do adapter (GitHub ``#N``/labels ↔ canônico ``IssueId``/``StatusCanonico``) com um
client fake que grava as chamadas — sem rede. Garante que o fleet, ao falar com a porta, obtém o
mesmo efeito de hoje no GitHub.
"""

from __future__ import annotations

import pytest

from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.github_provider import GithubIssueProvider
from roboto.issues.port import Issue, IssueId, IssueRef, Provider, StatusCanonico
from roboto.result import Ok, Result


class FakeGithubIssueClient:
    """Grava as chamadas e devolve respostas fixas (duck-typed p/ GithubIssueClient)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def create_issue(
        self, repo: str, title: str, body: str
    ) -> Result[GithubIssueRef, object]:
        self.calls.append(("create_issue", (repo, title, body)))
        return Ok(GithubIssueRef(repo=repo, number=777, url=f"https://x/{repo}/777"))

    async def update_issue(
        self, repo: str, number: int, *, title: str, body: str
    ) -> Result[None, object]:
        self.calls.append(("update_issue", (repo, number, title, body)))
        return Ok(None)

    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str, str], object]:
        self.calls.append(("get_issue", (repo, number)))
        return Ok(("Título", "Corpo", "alice"))

    async def get_issue_state(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("get_issue_state", (repo, number)))
        return Ok("open")

    async def get_issue_labels(self, repo: str, number: int) -> Result[list[str], object]:
        self.calls.append(("get_issue_labels", (repo, number)))
        return Ok(["status:to-do", "epic"])

    async def list_open_issues_full(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str, str, list[str], str, str]], object]:
        self.calls.append(("list_open_issues_full", (repo, limit)))
        return Ok([(1, "Ép", "corpo", ["epic", "status:in-progress"], "open", "renovate[bot]")])

    async def native_issue_links(
        self, repo: str, numbers: list[int]
    ) -> Result[list[tuple[int, int, str]], object]:
        self.calls.append(("native_issue_links", (repo, tuple(numbers))))
        return Ok([(1, 2, "subissue-native")])

    async def set_issue_state(self, repo: str, number: int, state: str) -> Result[None, object]:
        self.calls.append(("set_issue_state", (repo, number, state)))
        return Ok(None)

    async def set_issue_state_label(
        self, repo: str, number: int, label: str
    ) -> Result[None, object]:
        self.calls.append(("set_issue_state_label", (repo, number, label)))
        return Ok(None)

    async def add_label(self, repo: str, number: int, label: str) -> Result[None, object]:
        self.calls.append(("add_label", (repo, number, label)))
        return Ok(None)

    async def remove_label(self, repo: str, number: int, label: str) -> Result[None, object]:
        self.calls.append(("remove_label", (repo, number, label)))
        return Ok(None)


REPO = "org/app"


@pytest.mark.asyncio
async def test_list_open_issues_full_maps_to_canonical() -> None:
    provider = GithubIssueProvider(FakeGithubIssueClient())
    result = await provider.list_open_issues_full(REPO, limit=10)
    assert isinstance(result, Ok)
    issue = result.value[0]
    assert isinstance(issue, Issue)
    assert issue.id == IssueId.github(REPO, 1)
    assert issue.provider == Provider.GITHUB
    assert issue.status is StatusCanonico.IN_PROGRESS  # derivado da label status:*
    assert "epic" in issue.labels
    assert issue.author == "renovate[bot]"  # autor mapeado (p/ pular issue de bot, #455)


def test_is_bot_issue_detecta_bots_e_ignora_humano() -> None:
    from roboto.issues.port import is_bot_issue, is_bot_login

    def _mk(author: str) -> Issue:
        return Issue(id=IssueId.github(REPO, 97), title="Dep Dashboard", body="", author=author)

    assert is_bot_issue(_mk("renovate[bot]"))
    assert is_bot_issue(_mk("app/renovate"))
    assert is_bot_issue(_mk("dependabot[bot]"))
    assert is_bot_issue(_mk("github-actions[bot]"))
    assert not is_bot_issue(_mk("alice"))  # humano
    assert not is_bot_issue(_mk(""))  # autor desconhecido → não afirma bot
    assert is_bot_login("Renovate") and not is_bot_login("")


@pytest.mark.asyncio
async def test_native_links_become_canonical_ids() -> None:
    provider = GithubIssueProvider(FakeGithubIssueClient())
    result = await provider.native_issue_links(REPO, [IssueId.github(REPO, 1)])
    assert isinstance(result, Ok)
    source, target, kind = result.value[0]
    assert source == IssueId.github(REPO, 1)
    assert target == IssueId.github(REPO, 2)
    assert kind == "subissue-native"


@pytest.mark.asyncio
async def test_create_issue_returns_canonical_ref() -> None:
    provider = GithubIssueProvider(FakeGithubIssueClient())
    result = await provider.create_issue(REPO, "T", "B")
    assert isinstance(result, Ok)
    ref = result.value
    assert isinstance(ref, IssueRef)
    assert ref.id == IssueId.github(REPO, 777)
    assert ref.url.endswith("/777")


@pytest.mark.asyncio
async def test_set_status_writes_github_label() -> None:
    client = FakeGithubIssueClient()
    provider = GithubIssueProvider(client)
    result = await provider.set_status(IssueId.github(REPO, 5), StatusCanonico.IN_REVIEW)
    assert isinstance(result, Ok)
    assert ("set_issue_state_label", (REPO, 5, "status:in-review")) in client.calls


@pytest.mark.asyncio
async def test_crud_passthrough_uses_number_and_workspace() -> None:
    client = FakeGithubIssueClient()
    provider = GithubIssueProvider(client)
    issue_id = IssueId.github(REPO, 42)
    await provider.update_issue(issue_id, title="T", body="B")
    await provider.set_issue_state(issue_id, "closed")
    await provider.add_label(issue_id, "needs-human")
    await provider.remove_label(issue_id, "needs-human")
    state = await provider.get_issue_state(issue_id)
    labels = await provider.get_issue_labels(issue_id)
    issue = await provider.get_issue(issue_id)
    assert isinstance(state, Ok) and state.value == "open"
    assert isinstance(labels, Ok) and labels.value == ["status:to-do", "epic"]
    assert isinstance(issue, Ok) and issue.value.title == "Título"
    kinds = [name for name, _ in client.calls]
    assert kinds == [
        "update_issue", "set_issue_state", "add_label", "remove_label",
        "get_issue_state", "get_issue_labels", "get_issue",
    ]
