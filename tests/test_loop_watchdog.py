"""Watchdog do event-loop: detecta o loop congelado e dumpa os stacks (diagnóstico do hang)."""

from __future__ import annotations

import asyncio

from roboto.app import engine_loop
from roboto.app.engine_loop import _default_idle_timeout
from roboto.app.loop_watchdog import LoopWatchdog, should_dump


def test_default_idle_timeout_env_sobrepoe_e_fallback(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # live-config: ROBOTO_ENGINE_IDLE_TIMEOUT do os.environ vence (aguentar backoff de rate-limit)
    monkeypatch.setenv("ROBOTO_ENGINE_IDLE_TIMEOUT", "900")
    assert _default_idle_timeout() == 900.0
    # sem env → cai na constante do módulo (monkeypatchada em teste)
    monkeypatch.delenv("ROBOTO_ENGINE_IDLE_TIMEOUT", raising=False)
    monkeypatch.setattr(engine_loop, "ENGINE_IDLE_TIMEOUT", 42.0)
    assert _default_idle_timeout() == 42.0


def test_should_dump_so_quando_travado_e_armado() -> None:
    # travado (now - last_beat > stall) E armado → dumpa
    assert should_dump(last_beat=0.0, now=25.0, stall_seconds=20.0, armed=True) is True
    # travado mas JÁ dumpou (não armado) → não re-dumpa
    assert should_dump(last_beat=0.0, now=100.0, stall_seconds=20.0, armed=False) is False
    # loop vivo (dentro do stall) → não dumpa
    assert should_dump(last_beat=10.0, now=15.0, stall_seconds=20.0, armed=True) is False


def test_sequencia_dumpa_uma_vez_e_rearma() -> None:
    # simula as decisões do watcher ao longo de um episódio de travamento + recuperação
    armed = True
    assert should_dump(0.0, 25.0, 20.0, armed) is True  # travou → dumpa
    armed = False  # dumpou
    assert should_dump(0.0, 300.0, 20.0, armed) is False  # segue travado → NÃO re-dumpa
    # loop volta (heartbeat recente) → o watcher rearma; próximo travamento dumpa de novo
    armed = True
    assert should_dump(500.0, 505.0, 20.0, armed) is False  # vivo
    assert should_dump(500.0, 530.0, 20.0, armed) is True  # travou de novo → dumpa


async def test_heartbeat_carimba_last_beat() -> None:
    # o heartbeat (task no loop) atualiza last_beat enquanto o loop está vivo → sem falso dump.
    clock = {"t": 0.0}
    dumps: list[int] = []
    wd = LoopWatchdog(
        stall_seconds=20.0, beat_seconds=0.01, check_seconds=0.01,
        now=lambda: clock["t"], dump=lambda: dumps.append(1), log=lambda _m: None,
    )
    before = wd._last_beat
    task = asyncio.ensure_future(wd._heartbeat())
    clock["t"] = 5.0
    await asyncio.sleep(0.05)  # deixa o heartbeat rodar algumas voltas
    wd.stop()
    task.cancel()
    assert wd._last_beat == 5.0 and wd._last_beat != before  # carimbou o relógio atual
