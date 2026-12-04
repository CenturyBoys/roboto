"""Médico do grafo: auto-remove `status:blocked` quando as deps #N já fecharam."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.graph_doctor import is_stale_block, process_graph_doctor_tick
from roboto.orchestrator.model import Error
from roboto.result import Ok, Result


def _now() -> datetime:
    return datetime(2026, 11, 29, tzinfo=UTC)


def test_is_stale_block() -> None:
    assert is_stale_block([287], {287: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "open"}) is False  # uma aberta
    assert is_stale_block([], {}) is False  # sem dep → não mexe


class _FakeGithub:
    """GitHub fake: issues = {num: (body, state, labels)}; registra remoções e comentários."""

    def __init__(self, issues: dict[int, tuple[str, str, list[str]]]) -> None:
        self._issues = issues
        self.removed: list[tuple[int, str]] = []
        self.comments: list[int] = []

    async def list_open_issues_rich(
        self, repo: str, limit: int = 100
    ) -> Result[list[tuple[int, str, list[str]]], Error]:
        return Ok([(n, f"t{n}", lbl) for n, (_b, st, lbl) in self._issues.items() if st == "open"])

    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str], Error]:
        return Ok((f"t{number}", self._issues[number][0]))

    async def get_issue_state(self, repo: str, number: int) -> Result[str, Error]:
        return Ok(self._issues.get(number, ("", "open", []))[1])

    async def remove_label(self, repo: str, number: int, label: str) -> Result[None, Error]:
        self.removed.append((number, label))
        return Ok(None)

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]:
        self.comments.append(number)
        return Ok(None)


async def test_destrava_quando_dep_fechou() -> None:
    gh = _FakeGithub({
        287: ("raiz", "closed", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep fechada → destrava
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert curados == [288]
    assert (288, "status:blocked") in gh.removed
    assert 288 in gh.comments


async def test_nao_mexe_com_dep_aberta() -> None:
    gh = _FakeGithub({
        287: ("raiz", "open", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep ainda aberta
    })
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_nao_mexe_bloqueio_sem_dep_rastreavel() -> None:
    # status:blocked SEM "Depende de #N" no corpo → motivo humano/outro; não toca
    gh = _FakeGithub({288: ("bloqueado por motivo manual", "open", ["status:blocked"])})
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_ignora_issue_sem_label_de_bloqueio() -> None:
    gh = _FakeGithub({289: ("Depende de #288", "open", [])})  # sem status:blocked
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
