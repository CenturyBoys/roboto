"""list_runs: paginação (offset) + busca por issue (torre de controle — tela de Execuções)."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.orchestrator.model import GithubEvent
from roboto.orchestrator.store import InMemoryStore

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


async def _mk(store: InMemoryStore, issue_id: str, key: str) -> int:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id=issue_id, agent="impl", idempotency_key=key
    )
    r, _ = await store.insert_run_if_absent(ev, _T0)
    return r.id


async def test_offset_pagina_sem_repetir() -> None:
    store = InMemoryStore()
    for i in range(5):
        await _mk(store, str(i), f"k{i}")
    page1 = await store.list_runs("acme", 2, offset=0)
    page2 = await store.list_runs("acme", 2, offset=2)
    # ordenado por id DESC; páginas não se sobrepõem
    assert len(page1) == 2 and len(page2) == 2
    assert {r.id for r in page1}.isdisjoint({r.id for r in page2})


async def test_busca_por_issue() -> None:
    store = InMemoryStore()
    await _mk(store, "468", "a")
    await _mk(store, "469", "b")
    await _mk(store, "468", "c")
    so_468 = await store.list_runs("acme", 100, q="468")
    assert len(so_468) == 2
    assert all(r.issue_id == "468" for r in so_468)


async def test_busca_por_numero_da_execucao() -> None:
    # o operador digita o nº da EXECUÇÃO (run id) — tem que achar, mesmo que a issue seja outra.
    store = InMemoryStore()
    rid = await _mk(store, "999", "a")  # issue 999
    await _mk(store, "888", "b")
    achados = await store.list_runs("acme", 100, q=str(rid))
    assert [r.id for r in achados] == [rid]


async def test_sem_offset_nem_issue_e_retrocompativel() -> None:
    store = InMemoryStore()
    await _mk(store, "7", "x")
    todos = await store.list_runs("acme", 100)  # chamada antiga, sem kwargs novos
    assert len(todos) == 1
