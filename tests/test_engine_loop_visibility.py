"""Invariante de VISIBILIDADE do turno (drive_turn): nenhum run morre MUDO.

Todo caminho de falha (start falhou, motor emitiu FAILED, watchdog de inatividade) grava o MOTIVO
como session_event ANTES de ir a FAILED; e o início do turno emite um heartbeat. Sem isto, o stall
do provedor/motor deixava o run RUNNING/attempt=0 sem nenhum evento — ilegível pro operador.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from roboto.app.engine_loop import drive_turn
from roboto.engines.port import EngineEvent, EngineEventKind, RunSpec
from roboto.engines.stub import StubEngine
from roboto.orchestrator.model import Engine, Error, GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result

_T = datetime(2026, 12, 5, tzinfo=UTC)


async def _mk_run(store: InMemoryStore, agent: str = "refine") -> int:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="470", agent=agent, idempotency_key="k"
    )
    run, _ = await store.insert_run_if_absent(ev, _T)
    return run.id


async def _texts(store: InMemoryStore, run_id: int) -> list[str]:
    return [e.text for e in await store.session_events(run_id, 0, 100)]


async def test_heartbeat_de_inicio_marca_o_turno() -> None:
    store = InMemoryStore()
    rid = await _mk_run(store)
    engine = StubEngine([EngineEvent(EngineEventKind.FINISHED, tokens_in=1, tokens_out=1)])
    run = await store.get_run(rid)
    assert run is not None
    await drive_turn(engine, store, run=run, chat_id="1", now=_T)
    txts = await _texts(store, rid)
    assert any("motor iniciado" in t for t in txts)  # heartbeat visível antes de qualquer silêncio


async def test_motor_falhou_grava_motivo_antes_de_failed() -> None:
    store = InMemoryStore()
    rid = await _mk_run(store)
    engine = StubEngine([EngineEvent(EngineEventKind.FAILED, text="boom do provedor")])
    run = await store.get_run(rid)
    assert run is not None
    res = await drive_turn(engine, store, run=run, chat_id="1", now=_T)
    assert isinstance(res, Err)
    txts = await _texts(store, rid)
    assert any("boom do provedor" in t for t in txts)  # MOTIVO no feed, não mudo
    assert (await store.get_run(rid)).state is RunState.FAILED


async def test_watchdog_de_inatividade_grava_motivo() -> None:
    # motor que não emite nada e pendura → guarded_events levanta TimeoutError; o motivo tem que
    # aparecer no feed (antes ficava RUNNING→FAILED mudo). idle curto via env.
    import asyncio

    class _Hang:
        _engine = Engine.CLAUDE_CODE

        @property
        def engine(self) -> Engine:
            return self._engine

        async def start(self, spec: RunSpec) -> Result[str, Error]:
            return Ok("sess")

        async def events(self) -> AsyncIterator[EngineEvent]:
            await asyncio.Event().wait()  # pendura pra sempre, sem emitir
            yield EngineEvent(EngineEventKind.MESSAGE)  # inalcançável

    store = InMemoryStore()
    rid = await _mk_run(store)
    run = await store.get_run(rid)
    assert run is not None
    old = os.environ.get("ROBOTO_ENGINE_IDLE_TIMEOUT")
    os.environ["ROBOTO_ENGINE_IDLE_TIMEOUT"] = "0.05"
    try:
        res = await drive_turn(_Hang(), store, run=run, chat_id="1", now=_T)
    finally:
        if old is None:
            del os.environ["ROBOTO_ENGINE_IDLE_TIMEOUT"]
        else:
            os.environ["ROBOTO_ENGINE_IDLE_TIMEOUT"] = old
    assert isinstance(res, Err)
    txts = await _texts(store, rid)
    assert any("watchdog de inatividade" in t for t in txts)  # travou, mas DISSE que travou
    assert (await store.get_run(rid)).state is RunState.FAILED


async def test_excecao_inesperada_no_motor_nao_deixa_mudo() -> None:
    # camada 4 (gate #363): events() estoura exceção NÃO-TimeoutError (ex.: ImportError do SDK na
    # imagem sem motor) → o run vai a FAILED COM motivo, não fica RUNNING mudo.
    class _Boom:
        _engine = Engine.CLAUDE_CODE

        @property
        def engine(self) -> Engine:
            return self._engine

        async def start(self, spec: RunSpec) -> Result[str, Error]:
            return Ok("sess")

        async def events(self) -> AsyncIterator[EngineEvent]:
            raise ImportError("No module named 'claude_agent_sdk'")
            yield EngineEvent(EngineEventKind.MESSAGE)  # inalcançável

    store = InMemoryStore()
    rid = await _mk_run(store)
    run = await store.get_run(rid)
    assert run is not None
    res = await drive_turn(_Boom(), store, run=run, chat_id="1", now=_T)
    assert isinstance(res, Err)
    txts = await _texts(store, rid)
    assert any("erro inesperado no motor" in t and "claude_agent_sdk" in t for t in txts)
    assert (await store.get_run(rid)).state is RunState.FAILED


async def test_start_pendurado_vira_failed_sem_travar() -> None:
    # bug do conflict órfão: engine.start() PENDURA (spawn/handshake travado) ANTES do 1º evento →
    # o guarded_events (que cobre só eventos) nunca pega. O watchdog de START tem que falhar o run
    # (em vez de pendurar e congelar o laço). idle NÃO basta: tem que ser o start-timeout.
    import asyncio

    class _HangStart:
        _engine = Engine.CLAUDE_CODE

        @property
        def engine(self) -> Engine:
            return self._engine

        async def start(self, spec: RunSpec) -> Result[str, Error]:
            await asyncio.Event().wait()  # pendura no spawn pra sempre
            return Ok("sess")  # inalcançável

        async def events(self) -> AsyncIterator[EngineEvent]:
            yield EngineEvent(EngineEventKind.MESSAGE)  # nunca chega aqui

    store = InMemoryStore()
    rid = await _mk_run(store)
    run = await store.get_run(rid)
    assert run is not None
    old = os.environ.get("ROBOTO_ENGINE_START_TIMEOUT")
    os.environ["ROBOTO_ENGINE_START_TIMEOUT"] = "0.05"
    try:
        res = await drive_turn(_HangStart(), store, run=run, chat_id="1", now=_T)
    finally:
        if old is None:
            del os.environ["ROBOTO_ENGINE_START_TIMEOUT"]
        else:
            os.environ["ROBOTO_ENGINE_START_TIMEOUT"] = old
    assert isinstance(res, Err)
    txts = await _texts(store, rid)
    assert any("não iniciou no tempo" in t for t in txts)  # travou no start, mas DISSE + destravou
    assert (await store.get_run(rid)).state is RunState.FAILED


async def test_start_falhou_grava_motivo() -> None:
    class _NoStart:
        _engine = Engine.CLAUDE_CODE

        @property
        def engine(self) -> Engine:
            return self._engine

        async def start(self, spec: RunSpec) -> Result[str, Error]:
            return Err(Error("engine", "CLI não encontrado"))

        async def events(self) -> AsyncIterator[EngineEvent]:
            yield EngineEvent(EngineEventKind.MESSAGE)  # nunca chega aqui

    store = InMemoryStore()
    rid = await _mk_run(store)
    run = await store.get_run(rid)
    assert run is not None
    res = await drive_turn(_NoStart(), store, run=run, chat_id="1", now=_T)
    assert isinstance(res, Err)
    txts = await _texts(store, rid)
    assert any("não iniciou" in t and "CLI não encontrado" in t for t in txts)
    assert (await store.get_run(rid)).state is RunState.FAILED
