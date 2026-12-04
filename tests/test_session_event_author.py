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


async def test_issue_events_concatena_runs_da_issue_em_ordem() -> None:
    from roboto.orchestrator.model import GithubEvent

    store = InMemoryStore()

    async def mk(issue: str, key: str) -> int:
        ev = GithubEvent(
            tenant="acme", repo="a/b", issue_id=issue, agent="impl", idempotency_key=key
        )
        r, _ = await store.insert_run_if_absent(ev, _T)
        return r.id

    # dois runs da MESMA issue (refino depois impl) + um run de outra issue (não deve aparecer)
    r_refine = await mk("468", "k1")
    r_impl = await mk("468", "k2")
    r_other = await mk("999", "k3")
    await store.append_session_event("acme", r_refine, "message", _T, text="refinando")
    await store.append_session_event("acme", r_impl, "message", _T, text="codando")
    await store.append_session_event("acme", r_other, "message", _T, text="outra issue")

    evs = await store.issue_events("acme", "468", 0, 100)
    # só os 2 da issue 468, em ordem cronológica (refino antes de impl)
    assert [e.text for e in evs] == ["refinando", "codando"]
    assert {e.execution_id for e in evs} == {r_refine, r_impl}
