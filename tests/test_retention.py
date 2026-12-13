"""Retenção: poda o texto de session_event de issues FECHADAS e antigas (mantém abertas)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roboto.app.retention import process_retention_tick
from roboto.issues.port import IssueId
from roboto.orchestrator.model import Error, GithubEvent
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result

_NOW = datetime(2026, 12, 8, tzinfo=UTC)
_OLD = _NOW - timedelta(days=40)  # além do corte de 30d
_RECENT = _NOW - timedelta(days=2)  # dentro do corte


class _FakeProvider:
    """Fake da porta IssueProvider: estado por (repo, nº) do IssueId recebido."""

    def __init__(self, states: dict[tuple[str, int], str]) -> None:
        self._states = states

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        st = self._states.get((id.workspace, id.number))
        return Ok(st) if st else Err(Error("github", "not found"))


async def _seed_run_event(store: InMemoryStore, issue_id: str, at: datetime, text: str) -> int:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id=issue_id, agent="impl",
        idempotency_key=f"impl:acme/app:{issue_id}:{at.isoformat()}",
    )
    run, _ = await store.insert_run_if_absent(ev, at)
    await store.append_session_event("acme", run.id, "message", at, text=text)
    return run.id


async def test_poda_so_issue_fechada_e_antiga() -> None:
    store = InMemoryStore()
    await _seed_run_event(store, "100", _OLD, "texto velho de issue FECHADA")  # deve podar
    await _seed_run_event(store, "200", _OLD, "texto velho de issue ABERTA")  # preserva (aberta)
    await _seed_run_event(store, "300", _RECENT, "recente de fechada")  # preserva (novo)
    gh = _FakeProvider({
        ("acme/app", 100): "closed", ("acme/app", 200): "open",
        ("acme/app", 300): "closed",
    })

    acoes = await process_retention_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=_NOW, retention_days=30
    )
    assert acoes == [("acme/app", "100", 1)]  # só a #100 (fechada + antiga)

    # #100 teve o texto zerado; #200 e #300 intactos
    def _text(issue: str) -> str:
        run_ids = {rid for rid, r in store._runs.items() if r.issue_id == issue}
        return next(e.text for e in store._session_events if e.execution_id in run_ids)

    assert _text("100") == ""  # podado (metadados kind/at ficam)
    assert _text("200") == "texto velho de issue ABERTA"  # aberta → preservada
    assert _text("300") == "recente de fechada"  # recente → preservada


async def test_desligado_quando_retention_zero() -> None:
    store = InMemoryStore()
    await _seed_run_event(store, "100", _OLD, "qualquer")
    gh = _FakeProvider({("acme/app", 100): "closed"})
    acoes = await process_retention_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=_NOW, retention_days=0
    )
    assert acoes == []  # retention_days<=0 → no-op (nada podado)
