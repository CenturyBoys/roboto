"""Watchdog de inatividade do turno (engine_loop.guarded_events): no timeout, FECHA o gerador do
motor (mata o subprocesso do CLI) antes de propagar o TimeoutError — senão o processo fica órfão."""

from __future__ import annotations

import asyncio

import pytest

from roboto.app.engine_loop import guarded_events
from roboto.engines.port import EngineEvent, EngineEventKind


class _HangingEvents:
    """Gerador de eventos que emite 1 evento e depois PENDURA (simula o Bash bloqueante). Registra
    se foi fechado via aclose() — é o que mata o subprocesso de verdade."""

    def __init__(self) -> None:
        self.closed = False
        self._emitted = False

    def __aiter__(self) -> _HangingEvents:
        return self

    async def __anext__(self) -> EngineEvent:
        if not self._emitted:
            self._emitted = True
            return EngineEvent(EngineEventKind.TOOL_CALL, tool="Bash")
        await asyncio.Event().wait()  # pendura pra sempre (nunca mais emite)
        raise AssertionError("inalcançável")

    async def aclose(self) -> None:
        self.closed = True


async def test_timeout_fecha_o_gerador_do_motor() -> None:
    src = _HangingEvents()
    got: list[EngineEvent] = []
    with pytest.raises(TimeoutError):
        async for ev in guarded_events(src, idle_timeout=0.05):
            got.append(ev)
    assert [e.tool for e in got] == ["Bash"]  # recebeu o 1º evento
    assert src.closed is True  # e FECHOU o gerador no timeout (sem isto o subprocesso vaza)


async def test_sem_timeout_nao_fecha_nem_levanta() -> None:
    # caminho feliz: o stream termina sozinho (StopAsyncIteration) → sem TimeoutError, sem aclose.
    class _Fin:
        def __init__(self) -> None:
            self.closed = False
            self._n = 0

        def __aiter__(self) -> _Fin:
            return self

        async def __anext__(self) -> EngineEvent:
            self._n += 1
            if self._n == 1:
                return EngineEvent(EngineEventKind.MESSAGE, text="oi")
            raise StopAsyncIteration

        async def aclose(self) -> None:
            self.closed = True

    src = _Fin()
    got = [ev async for ev in guarded_events(src, idle_timeout=5.0)]
    assert [e.text for e in got] == ["oi"]
    assert src.closed is False  # terminou naturalmente, não precisou fechar à força
