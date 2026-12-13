"""P1 — GithubPrProvider por trás da porta PullRequestProvider (D §8.7).

Testa a tradução PR ``#N`` ↔ ``PrId`` com um client fake (sem rede). O port de PR é ortogonal ao de
issue: o adapter GitHub implementa ambos; Jira/Monday/Trello implementam só o de issue.
"""

from __future__ import annotations

import pytest

from roboto.github.app import IssueRef as GithubIssueRef
from roboto.issues.github_provider import GithubPrProvider
from roboto.issues.port import PrId, PrRef
from roboto.result import Ok, Result

REPO = "org/app"


class FakePrClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def open_pr(
        self, repo: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[GithubIssueRef, object]:
        self.calls.append(("open_pr", (repo, title, head, base, draft)))
        return Ok(GithubIssueRef(repo=repo, number=99, url=f"https://x/{repo}/pull/99"))

    async def get_pr(self, repo: str, number: int) -> Result[tuple[str, str], object]:
        self.calls.append(("get_pr", (repo, number)))
        return Ok(("PR", "corpo"))

    async def get_pr_diff(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("get_pr_diff", (repo, number)))
        return Ok("diff")

    async def get_pr_head(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("get_pr_head", (repo, number)))
        return Ok("abc123")

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, object]:
        self.calls.append(("comment_pr", (repo, number, body)))
        return Ok(None)

    async def get_pr_comments(self, repo: str, number: int) -> Result[list[str], object]:
        self.calls.append(("get_pr_comments", (repo, number)))
        return Ok(["c1"])

    async def submit_review(
        self, repo: str, number: int, body: str, comments: list[tuple[str, int, str]]
    ) -> Result[None, object]:
        self.calls.append(("submit_review", (repo, number, body, tuple(comments))))
        return Ok(None)

    async def add_pr_label(self, repo: str, number: int, label: str) -> Result[None, object]:
        self.calls.append(("add_pr_label", (repo, number, label)))
        return Ok(None)

    async def mark_pr_ready(self, repo: str, number: int) -> Result[None, object]:
        self.calls.append(("mark_pr_ready", (repo, number)))
        return Ok(None)

    async def find_open_pr(self, repo: str, head_branch: str) -> Result[int | None, object]:
        self.calls.append(("find_open_pr", (repo, head_branch)))
        return Ok(99)

    async def check_failures(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("check_failures", (repo, number)))
        return Ok("")

    async def pr_merged(self, repo: str, number: int) -> Result[bool, object]:
        self.calls.append(("pr_merged", (repo, number)))
        return Ok(True)

    async def pr_mergeable_state(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("pr_mergeable_state", (repo, number)))
        return Ok("clean")

    async def update_pr_branch(self, repo: str, number: int) -> Result[str, object]:
        self.calls.append(("update_pr_branch", (repo, number)))
        return Ok("updated")

    async def merge_pr(self, repo: str, number: int) -> Result[bool, object]:
        self.calls.append(("merge_pr", (repo, number)))
        return Ok(True)


@pytest.mark.asyncio
async def test_open_pr_returns_canonical_prref() -> None:
    provider = GithubPrProvider(FakePrClient())  # type: ignore[arg-type]
    result = await provider.open_pr(REPO, title="T", body="B", head="feat/x")
    assert isinstance(result, Ok)
    ref = result.value
    assert isinstance(ref, PrRef)
    assert ref.id == PrId.github(REPO, 99)
    assert ref.url.endswith("/pull/99")


@pytest.mark.asyncio
async def test_find_open_pr_maps_number_to_prid() -> None:
    provider = GithubPrProvider(FakePrClient())  # type: ignore[arg-type]
    found = await provider.find_open_pr(REPO, "feat/x")
    assert isinstance(found, Ok)
    assert found.value == PrId.github(REPO, 99)


@pytest.mark.asyncio
async def test_pr_ops_passthrough_use_number_and_workspace() -> None:
    client = FakePrClient()
    provider = GithubPrProvider(client)  # type: ignore[arg-type]
    pr = PrId.github(REPO, 42)
    assert isinstance(await provider.get_pr(pr), Ok)
    assert isinstance(await provider.get_pr_diff(pr), Ok)
    assert isinstance(await provider.get_pr_head(pr), Ok)
    assert isinstance(await provider.comment_pr(pr, "oi"), Ok)
    assert isinstance(await provider.submit_review(pr, "r", [("a.py", 1, "x")]), Ok)
    merged = await provider.pr_merged(pr)
    state = await provider.pr_mergeable_state(pr)
    assert isinstance(merged, Ok) and merged.value is True
    assert isinstance(state, Ok) and state.value == "clean"
    # todas as chamadas passaram (REPO, 42) ao client
    assert all(args[:2] == (REPO, 42) for name, args in client.calls if name != "open_pr")
