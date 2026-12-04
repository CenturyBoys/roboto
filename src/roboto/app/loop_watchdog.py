"""Watchdog do event-loop: detecta quando o loop asyncio CONGELA e dumpa o stack de todas as
threads (faulthandler) pro stderr — diagnostica o hang que derrubou o cockpit (loop bloqueado por
uma chamada SÍNCRONA no thread do loop: sem HTTP, sem laços).

Como funciona: um HEARTBEAT (task async) carimba ``last_beat`` a cada ``beat``s; um WATCHER numa
THREAD SEPARADA (fora do loop — senão travaria junto) checa se ``last_beat`` ficou velho > ``stall``
segundos. Se sim, o loop travou → dumpa os stacks (a linha exata do bloqueio) UMA vez por episódio
(rearma quando o loop volta). Barato, sem dependência externa.

O dump só funciona se o thread travado NÃO segura o GIL (bloqueio em I/O/syscall — estado `S`, o
caso observado). CPU-bound em C (segurando o GIL) não dumpa — mas aí o `State` seria `R`.
"""

from __future__ import annotations

import asyncio
import faulthandler
import sys
import threading
import time
from collections.abc import Callable


def should_dump(last_beat: float, now: float, stall_seconds: float, armed: bool) -> bool:
    """Puro/testável: o loop está travado (sem heartbeat > stall) E ainda não dumpou neste episódio?
    ``armed`` = já dumpou (não re-dumpa até o loop voltar). Retorna True = dumpar agora."""
    return armed and (now - last_beat) > stall_seconds


class LoopWatchdog:
    """Heartbeat + watcher-thread. ``start()`` liga; ``stop()`` desliga. Injetável em teste
    (``now``/``dump``/``log``)."""

    def __init__(
        self,
        *,
        stall_seconds: float = 20.0,
        beat_seconds: float = 2.0,
        check_seconds: float = 2.0,
        now: Callable[[], float] = time.monotonic,
        dump: Callable[[], None] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self._stall = stall_seconds
        self._beat = beat_seconds
        self._check = check_seconds
        self._now = now
        self._dump = dump or _dump_all_threads
        self._log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        self._last_beat = now()
        self._armed = True  # True = pronto p/ dumpar; vira False após dumpar até o loop voltar
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._beater: asyncio.Task[None] | None = None

    async def _heartbeat(self) -> None:
        while not self._stop.is_set():
            self._last_beat = self._now()  # loop vivo: carimba
            try:
                await asyncio.sleep(self._beat)
            except asyncio.CancelledError:
                return

    def _watch(self) -> None:
        # roda numa THREAD separada: se o loop travar, esta thread ainda acorda e dumpa.
        while not self._stop.wait(self._check):
            now = self._now()
            if should_dump(self._last_beat, now, self._stall, self._armed):
                age = now - self._last_beat
                self._log(f"[watchdog] event-loop TRAVADO há {age:.1f}s — dump dos stacks ↓")
                self._dump()
                self._armed = False  # não re-dumpa o mesmo episódio
            elif (now - self._last_beat) <= self._stall:
                self._armed = True  # loop voltou → rearma p/ o próximo episódio

    def start(self) -> None:
        faulthandler.enable()
        self._beater = asyncio.ensure_future(self._heartbeat())
        self._thread = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._beater is not None:
            self._beater.cancel()


def _dump_all_threads() -> None:
    faulthandler.dump_traceback(all_threads=True, file=sys.stderr)
