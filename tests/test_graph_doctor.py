"""Médico do grafo: auto-remove `status:blocked` quando as deps #N já fecharam."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.graph_doctor import is_stale_block, process_graph_doctor_tick
from roboto.issues.port import Issue, IssueId
from roboto.orchestrator.model import Error
from roboto.result import Ok, Result


def _now() -> datetime:
    return datetime(2026, 11, 29, tzinfo=UTC)


def test_is_stale_block() -> None:
    assert is_stale_block([287], {287: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "open"}) is False  # uma aberta
    assert is_stale_block([], {}) is False  # sem dep → não mexe


class _FakeProvider:
    """Fake da porta: issues = {num: (body, state, labels)}; grava remoções/comentários."""

    def __init__(self, issues: dict[int, tuple[str, str, list[str]]]) -> None:
        self._issues = issues
        self.removed: list[tuple[int, str]] = []
        self.comments: list[int] = []

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        return Ok([
            Issue(id=IssueId.github(workspace, n), title=f"t{n}", body=b, state=st, labels=lbl)
            for n, (b, st, lbl) in self._issues.items() if st == "open"
        ])

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        return Ok(self._issues.get(id.number, ("", "open", []))[1])

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        self.removed.append((id.number, label))
        return Ok(None)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        self.comments.append(id.number)
        return Ok(None)


async def test_destrava_quando_dep_fechou() -> None:
    gh = _FakeProvider({
        287: ("raiz", "closed", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep fechada → destrava
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert curados == [288]
    assert (288, "status:blocked") in gh.removed
    assert 288 in gh.comments


async def test_nao_mexe_com_dep_aberta() -> None:
    gh = _FakeProvider({
        287: ("raiz", "open", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep ainda aberta
    })
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_nao_mexe_bloqueio_sem_dep_rastreavel() -> None:
    # status:blocked SEM "Depende de #N" no corpo → motivo humano/outro; não toca
    gh = _FakeProvider({288: ("bloqueado por motivo manual", "open", ["status:blocked"])})
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_ignora_issue_sem_label_de_bloqueio() -> None:
    gh = _FakeProvider({289: ("Depende de #288", "open", [])})  # sem status:blocked
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
