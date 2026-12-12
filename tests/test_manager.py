"""Módulo do gerente (escada worker→gerente→humano, fatia 1 do épico #322)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

from roboto.app.manager import manager_prompt, manager_takeover_prompt, run_manager
from roboto.app.pr_cycle import manager_rescue_to_pr
from roboto.engines.port import EngineEvent, EngineEventKind, RunSpec
from roboto.issues.port import Issue, PrId, PrRef
from roboto.orchestrator.model import Engine, Error, Run, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result


def test_manager_prompt_tem_mandato_de_supervisor() -> None:
    p = manager_prompt("typecheck", "error TS2322 ...", "feat(core): bracket", "corpo da issue")
    assert "SENIOR ENGINEER" in p or "MANAGER" in p
    assert "typecheck" in p  # cita o gate que reprovou
    assert "error TS2322" in p  # inclui a saída vermelha
    assert "human DECISION" in p  # só escala pro humano se precisar de DECISÃO humana
    assert "Do NOT weaken" in p  # não pode gutar teste pra passar


def test_manager_takeover_prompt_pede_implementar_e_nao_bloquear() -> None:
    p = manager_takeover_prompt("feat: bracket", "corpo", "TimeoutError")
    assert "TAKEOVER" in p or "taking over" in p
    assert "feat: bracket" in p and "corpo" in p  # a spec da task
    assert "TimeoutError" in p  # contexto da falha do worker
    assert "do NOT start servers" in p or "block" in p  # anti-stall (não subir server que trava)
    assert "Do NOT commit" in p  # o harness commita


class _FakeMgr:
    """Motor-gerente fake: registra que rodou; devolve um script de eventos."""

    def __init__(self, fail_start: bool = False) -> None:
        self.started = False
        self._fail = fail_start

    @property
    def engine(self) -> Engine:
        return Engine.CLAUDE_CODE

    async def start(self, spec: RunSpec) -> Result[str, Error]:
        if self._fail:
            return Err(Error("engine", "não iniciou"))
        self.started = True
        return Ok("sess")

    async def events(self) -> AsyncIterator[EngineEvent]:
        yield EngineEvent(EngineEventKind.MESSAGE, text="consertando…")
        yield EngineEvent(EngineEventKind.FINISHED)


async def test_run_manager_arranca_o_motor() -> None:
    mgr = _FakeMgr()
    ok = await run_manager(
        lambda: mgr, tenant="acme", repo="acme/app", workdir="/w", prompt="resolva",
    )
    assert ok is True
    assert mgr.started is True


async def test_run_manager_false_se_motor_nao_inicia() -> None:
    ok = await run_manager(
        lambda: _FakeMgr(fail_start=True), tenant="acme", repo="acme/app", workdir="/w",
        prompt="resolva",
    )
    assert ok is False


async def test_run_manager_persiste_eventos_com_author_manager() -> None:
    # com store/execution_id/now, o gerente vira visível no feed da Thread como author="manager"
    store = InMemoryStore()
    now = datetime(2026, 12, 4, tzinfo=UTC)
    ok = await run_manager(
        lambda: _FakeMgr(), tenant="acme", repo="acme/app", workdir="/w", prompt="resolva",
        store=store, execution_id=7, now=now,
    )
    assert ok is True
    evs = await store.session_events(7, 0, 10)
    assert [(e.kind, e.author, e.text) for e in evs] == [("message", "manager", "consertando…")]


# --- escada worker→gerente→humano na FALHA de implementação (manager_rescue_to_pr) ---------------

def _run(rid: int = 7) -> Run:
    t = datetime(2026, 1, 1, tzinfo=UTC)
    return Run(
        id=rid, tenant="acme", repo="acme/app", issue_id="288", agent="impl",
        state=RunState.RUNNING, attempt=1, idempotency_key="k", created_at=t, updated_at=t,
    )


class _FakeGH:
    def __init__(self, open_existing: int | None = None) -> None:
        self.opened: list[dict] = []
        self._existing = open_existing

    async def get_issue(self, id):  # type: ignore[no-untyped-def]
        return Ok(Issue(id=id, title="feat: bracket", body="corpo da issue"))

    async def find_open_pr(self, repo: str, branch: str):  # type: ignore[no-untyped-def]
        return Ok(PrId.github(repo, self._existing) if self._existing is not None else None)

    async def open_pr(self, repo: str, *, title: str, body: str, head: str, base: str):  # type: ignore[no-untyped-def]
        self.opened.append({"title": title, "head": head, "base": base, "body": body})
        return Ok(PrRef(id=PrId.github(repo, 123)))


class _FakeGit:
    def __init__(self, changed: list[str]) -> None:
        self._changed = changed
        self.pushed: list[str] = []
        self.commits: list[str] = []

    async def commit_all(self, message: str) -> None:
        self.commits.append(message)

    async def changed_files(self, base: str) -> list[str]:
        return self._changed

    async def strip_coauthors(self, base: str) -> None:
        self.stripped = True

    async def push(self, name: str) -> None:
        self.pushed.append(name)


class _FakeStore:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.effects: list[str] = []

    async def append_session_event(  # type: ignore[no-untyped-def]
        self, tenant, run_id, kind, now, *, text="", tool="", session_id=None, author="worker"
    ):
        self.events.append(text)

    async def enqueue_effect(self, tenant, run_id, etype, payload, key, now):  # type: ignore[no-untyped-def]
        self.effects.append(key)


async def test_rescue_abre_pr_quando_gerente_produz_mudanca(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("roboto.app.pr_cycle.autoformat", lambda _w: _noop())
    gh, git, store = _FakeGH(), _FakeGit(changed=["src/x.ts"]), _FakeStore()
    ok = await manager_rescue_to_pr(
        lambda: _FakeMgr(), github=gh, git=git, store=store, run=_run(),  # type: ignore[arg-type]
        workdir="/w", base="develop", failure="TimeoutError",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert ok is True
    assert git.pushed == ["roboto/run-7"]  # empurrou a branch do run
    assert git.stripped is True  # garantiu 'sem co-autor' ANTES do push
    assert gh.opened and gh.opened[0]["base"] == "develop"  # abriu o PR na base certa
    _body = gh.opened[0]["body"]
    assert "Fecha #288" in _body and "Arquivos alterados" in _body  # corpo RICO, não stub
    assert any("abriu o PR #123" in e for e in store.events)


async def test_rescue_escala_humano_sem_mudanca(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("roboto.app.pr_cycle.autoformat", lambda _w: _noop())
    gh, git, store = _FakeGH(), _FakeGit(changed=[]), _FakeStore()  # gerente não mudou nada
    ok = await manager_rescue_to_pr(
        lambda: _FakeMgr(), github=gh, git=git, store=store, run=_run(),  # type: ignore[arg-type]
        workdir="/w", base="develop", failure="engine FAILED",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert ok is False
    assert git.pushed == []  # NÃO empurra PR vazio
    assert not gh.opened
    assert any("precisa de humano" in e for e in store.events)


async def test_rescue_reaproveita_pr_aberto(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("roboto.app.pr_cycle.autoformat", lambda _w: _noop())
    gh, git, store = _FakeGH(open_existing=99), _FakeGit(changed=["a.py"]), _FakeStore()
    ok = await manager_rescue_to_pr(
        lambda: _FakeMgr(), github=gh, git=git, store=store, run=_run(),  # type: ignore[arg-type]
        workdir="/w", base="main", failure="x", now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert ok is True
    assert not gh.opened  # reaproveitou o PR #99 existente (não abriu outro)
    assert any("PR #99" in e for e in store.events)


async def _noop() -> None:
    return None
