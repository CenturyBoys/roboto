"""author no session_event (conversa-frota, fatia 3): default worker; human/system explícitos."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.orchestrator.store import InMemoryStore

_T = datetime(2026, 12, 4, tzinfo=UTC)


async def test_author_default_e_worker() -> None:
    store = InMemoryStore()
    e = await store.append_session_event("acme", 1, "message", _T, text="oi")
    assert e.author == "worker"  # caminho normal do motor — retrocompat


async def test_author_explicito_persiste_e_volta_no_select() -> None:
    store = InMemoryStore()
    await store.append_session_event("acme", 1, "user", _T, text="use pnpm", author="human")
    await store.append_session_event("acme", 1, "message", _T, text="🔒 bloqueado", author="system")
    evs = await store.session_events(1, 0, 10)
    assert [e.author for e in evs] == ["human", "system"]
