"""Thread-por-issue no cockpit: GET /issues/{n}/events devolve {events, phases}.

Guarda contra a regressão do #366 (a Route sumiu num merge → o chat da issue levava 404). Este teste
TRAVA o endpoint: existência + shape (feed cronológico de TODOS os runs da issue + mapa de fases).
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from roboto.orchestrator.model import GithubEvent
from roboto.orchestrator.store import InMemoryStore
from roboto.web.console import build_console

_T = datetime(2026, 12, 6, tzinfo=UTC)
_TOKEN = "console-secret"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def _console(store: InMemoryStore) -> httpx.AsyncClient:
    app = build_console(store, tenant="acme", token=_TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def _run(store: InMemoryStore, issue: str, agent: str, key: str) -> int:
    ev = GithubEvent(tenant="acme", repo="a/b", issue_id=issue, agent=agent, idempotency_key=key)
    r, _ = await store.insert_run_if_absent(ev, _T)
    return r.id


async def test_issue_events_concatena_runs_e_mapeia_fases() -> None:
    store = InMemoryStore()
    r_refine = await _run(store, "470", "refine", "k1")
    r_impl = await _run(store, "470", "impl", "k2")
    r_outra = await _run(store, "999", "refine", "k3")
    await store.append_session_event("acme", r_refine, "message", _T, text="refinando")
    await store.append_session_event("acme", r_impl, "message", _T, text="codando")
    await store.append_session_event("acme", r_outra, "message", _T, text="outra issue")

    async with _console(store) as c:
        resp = await c.get("/issues/470/events", headers=_AUTH)
    assert resp.status_code == 200  # a Route EXISTE (regressão #366: era 404)
    body = resp.json()
    # feed cronológico só da issue 470 (não vaza a 999), com a fronteira de fase (execution_id)
    assert [e["text"] for e in body["events"]] == ["refinando", "codando"]
    assert {e["execution_id"] for e in body["events"]} == {r_refine, r_impl}
    # mapa run_id -> {agent, state, tokens, cost_usd} (OBJETO; a UI rotula o card, tinge o avatar e
    # mostra custo por fase). Era só a string do agente → card sem label/estado/custo.
    assert body["phases"][str(r_refine)]["agent"] == "refine"
    assert body["phases"][str(r_impl)]["agent"] == "impl"
    assert body["phases"][str(r_refine)]["state"] == "queued"  # estado do run entra no objeto


async def test_issue_events_exige_auth() -> None:
    store = InMemoryStore()
    async with _console(store) as c:
        assert (await c.get("/issues/470/events")).status_code == 401
