"""P2 (#448) — NativeIssueProvider por trás da porta IssueProvider.

Exercita a superfície inteira do ``IssueProvider`` contra o ``InMemoryNativeIssueStore`` + um
espelho fake: create→get→update→label→comment→edge→native_issue_links→list_open→set_status→close.
Garante
(a) que o adapter traduz corretamente store↔canônico, (b) que CADA mutação dispara uma escrita no
espelho (write-through, §8.3) e (c) que uma FALHA do espelho NÃO barra a operação no pg (a verdade).
Também unit-testa a função pura ``render_issue_md``. Sem rede e sem Postgres.
"""

from __future__ import annotations

import pytest

from roboto.issues.native_mirror import render_issue_md
from roboto.issues.native_provider import NativeIssueProvider
from roboto.issues.native_store import InMemoryNativeIssueStore
from roboto.issues.port import Issue, IssueId, IssueRef, Provider, StatusCanonico
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

TENANT = "acme"
REPO = "org/app"


class FakeMirror:
    """Espelho fake: grava as escritas recebidas. ``fail=True`` simula falha de I/O do espelho."""

    def __init__(self, *, fail: bool = False) -> None:
        self.writes: list[tuple[str, int, str]] = []
        self._fail = fail

    async def write(self, repo: str, number: int, markdown: str) -> Result[None, Error]:
        self.writes.append((repo, number, markdown))
        if self._fail:
            return Err(Error(kind="effect", message="disco cheio"))
        return Ok(None)


def _provider(*, fail_mirror: bool = False) -> tuple[NativeIssueProvider, FakeMirror]:
    mirror = FakeMirror(fail=fail_mirror)
    provider = NativeIssueProvider(
        InMemoryNativeIssueStore(), tenant=TENANT, mirror=mirror
    )
    return provider, mirror


@pytest.mark.asyncio
async def test_provider_identity_is_native() -> None:
    provider, _ = _provider()
    assert provider.provider == Provider.NATIVE


@pytest.mark.asyncio
async def test_create_assigns_serial_number_per_repo() -> None:
    provider, _ = _provider()
    first = await provider.create_issue(REPO, "T1", "B1")
    second = await provider.create_issue(REPO, "T2", "B2")
    assert isinstance(first, Ok) and isinstance(second, Ok)
    assert first.value == IssueRef(id=IssueId.native(REPO, 1))
    assert second.value.id == IssueId.native(REPO, 2)
    # repo distinto reinicia a contagem (serial é por (tenant, repo))
    other = await provider.create_issue("org/other", "X", "Y")
    assert isinstance(other, Ok) and other.value.id == IssueId.native("org/other", 1)


@pytest.mark.asyncio
async def test_full_lifecycle_round_trip() -> None:
    provider, mirror = _provider()
    created = await provider.create_issue(REPO, "Título", "Corpo")
    assert isinstance(created, Ok)
    iid = created.value.id

    # get → canônico
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok)
    assert got.value.id == iid
    assert got.value.provider == Provider.NATIVE
    assert got.value.title == "Título"
    assert got.value.status is StatusCanonico.BACKLOG
    assert got.value.state == "open"

    # update
    await provider.update_issue(iid, title="Novo", body="Outro corpo")
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.title == "Novo" and got.value.body == "Outro corpo"

    # label add/remove
    await provider.add_label(iid, "epic")
    await provider.add_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and set(labels.value) == {"epic", "needs-human"}
    await provider.remove_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and labels.value == ["epic"]

    # assignee
    await provider.add_assignee(iid, "potter")
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.assignees == ["potter"]

    # comentário
    await provider.comment(iid, "primeiro comentário")
    comments = await provider.get_comments(iid)
    assert isinstance(comments, Ok) and comments.value == ["primeiro comentário"]

    # set_status
    await provider.set_status(iid, StatusCanonico.IN_PROGRESS)
    state = await provider.get_issue_state(iid)
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.status is StatusCanonico.IN_PROGRESS
    assert isinstance(state, Ok) and state.value == "open"

    # fecha
    await provider.set_issue_state(iid, "closed")
    state = await provider.get_issue_state(iid)
    assert isinstance(state, Ok) and state.value == "closed"
    # fechada some da lista de abertas
    open_full = await provider.list_open_issues_full(REPO)
    assert isinstance(open_full, Ok) and open_full.value == []


@pytest.mark.asyncio
async def test_native_links_read_from_edge_graph() -> None:
    provider, _ = _provider()
    a = await provider.create_issue(REPO, "A", "")
    b = await provider.create_issue(REPO, "B", "")
    assert isinstance(a, Ok) and isinstance(b, Ok)
    await provider.add_edge(REPO, a.value.id.number, b.value.id.number, "depends_on")
    links = await provider.native_issue_links(REPO, [a.value.id])
    assert isinstance(links, Ok)
    source, target, kind = links.value[0]
    assert source == IssueId.native(REPO, a.value.id.number)
    assert target == IssueId.native(REPO, b.value.id.number)
    assert kind == "depends_on"


@pytest.mark.asyncio
async def test_list_open_issues_light() -> None:
    provider, _ = _provider()
    await provider.create_issue(REPO, "Primeira", "corpo")
    await provider.create_issue(REPO, "Segunda", "corpo")
    light = await provider.list_open_issues(REPO)
    assert isinstance(light, Ok)
    assert light.value == [(1, "Primeira"), (2, "Segunda")]


@pytest.mark.asyncio
async def test_list_recent_comments() -> None:
    provider, _ = _provider()
    created = await provider.create_issue(REPO, "T", "B")
    assert isinstance(created, Ok)
    await provider.comment(created.value.id, "oi")
    recent = await provider.list_recent_comments(REPO)
    assert isinstance(recent, Ok)
    assert recent.value[0][1] == 1  # issue_number
    assert recent.value[0][2] == "oi"


@pytest.mark.asyncio
async def test_every_mutation_writes_to_mirror() -> None:
    provider, mirror = _provider()
    created = await provider.create_issue(REPO, "T", "B")
    assert isinstance(created, Ok)
    iid = created.value.id
    assert len(mirror.writes) == 1  # create já escreveu

    before = len(mirror.writes)
    await provider.update_issue(iid, title="T2", body="B2")
    await provider.add_label(iid, "epic")
    await provider.remove_label(iid, "epic")
    await provider.set_status(iid, StatusCanonico.DONE)
    await provider.set_issue_state(iid, "closed")
    await provider.comment(iid, "c")
    await provider.add_assignee(iid, "potter")
    # 7 mutações → 7 novas escritas
    assert len(mirror.writes) - before == 7


@pytest.mark.asyncio
async def test_mirror_failure_does_not_fail_pg_op() -> None:
    provider, mirror = _provider(fail_mirror=True)
    created = await provider.create_issue(REPO, "T", "B")
    # pg é a verdade: create devolve Ok mesmo com o espelho FALHANDO (§8.3)
    assert isinstance(created, Ok)
    assert len(mirror.writes) == 1  # tentou escrever (e falhou)
    label = await provider.add_label(created.value.id, "epic")
    assert isinstance(label, Ok)
    # e o estado no pg está íntegro
    got = await provider.get_issue(created.value.id)
    assert isinstance(got, Ok) and got.value.labels == ["epic"]


@pytest.mark.asyncio
async def test_no_mirror_configured_is_noop() -> None:
    provider = NativeIssueProvider(InMemoryNativeIssueStore(), tenant=TENANT, mirror=None)
    created = await provider.create_issue(REPO, "T", "B")
    assert isinstance(created, Ok)  # sem espelho, a operação segue normal


@pytest.mark.asyncio
async def test_get_missing_issue_is_err() -> None:
    provider, _ = _provider()
    got = await provider.get_issue(IssueId.native(REPO, 999))
    assert isinstance(got, Err) and got.error.kind == "db"


def test_render_issue_md_front_matter() -> None:
    issue = Issue(
        id=IssueId.native(REPO, 7),
        title="Fazer X",
        body="Descrição da issue.",
        state="open",
        status=StatusCanonico.IN_REVIEW,
        labels=["epic", "backend"],
    )
    edges = [
        (IssueId.native(REPO, 7), IssueId.native(REPO, 3), "depends_on"),
        (IssueId.native(REPO, 7), IssueId.native(REPO, 1), "epic"),
    ]
    md = render_issue_md(issue, issue.labels, edges, ["comentário 1"])
    assert md.startswith("---\n")
    assert "status: in-review" in md
    assert "state: open" in md
    assert "labels: [epic, backend]" in md
    assert "deps: [#3]" in md
    assert "epic: #1" in md
    assert "# Fazer X" in md
    assert "Descrição da issue." in md
    assert "- comentário 1" in md


def test_render_issue_md_without_status_or_deps() -> None:
    issue = Issue(id=IssueId.native(REPO, 2), title="T", body="B", status=None)
    md = render_issue_md(issue, [], [], [])
    assert "status: \n" in md
    assert "labels: []" in md
    assert "deps: []" in md
    assert "epic: \n" in md
