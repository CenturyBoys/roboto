"""Laços: run_periodic para limpo via Event; poll_tick despacha e esclarece não-roteados."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from roboto.app.loops import poll_tick, process_stall_watchdog, run_periodic
from roboto.channels.model import InboundMessage, MessageKind, OutboundMessage
from roboto.llm.stub import StubModelGateway, StubTranscriber
from roboto.orchestrator.model import GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


async def _running_run(store: InMemoryStore, when: datetime, issue: str = "7") -> int:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id=issue, agent="impl", idempotency_key=f"k{issue}"
    )
    run, _ = await store.insert_run_if_absent(ev, when)
    await store.set_state(run.id, RunState.RUNNING, when)  # updated_at = when (sem evento ainda)
    return run.id


async def test_watchdog_re_enfileira_zumbi_na_primeira_vez() -> None:
    # SELF-HEAL: 1º zombie (attempt=0) → re-enfileira (QUEUED, attempt=1), NÃO dead-letter — crash
    # transitório do motor se auto-cura sem humano.
    store = InMemoryStore()
    rid = await _running_run(store, _T0)  # RUNNING attempt=0, "última atividade" = _T0
    agora = _T0 + timedelta(seconds=1200)  # 20min de silêncio > limite 900s
    mortos = await process_stall_watchdog(
        store, tenant="acme", now=agora, zombie_timeout_s=900.0, is_live=lambda _rid: False,
    )
    assert mortos == [rid]
    run = next(r for r in await store.list_runs("acme", 10) if r.id == rid)
    assert run.state is RunState.QUEUED and run.attempt == 1  # re-enfileirado (self-heal)
    evs = await store.session_events(rid, 0, 50)
    assert any("watchdog" in e.text for e in evs)  # motivo GRAVADO (observável)
    assert any("re-enfileirando" in e.text for e in evs)


async def test_watchdog_dead_letter_se_morre_de_novo() -> None:
    # morreu DE NOVO (attempt >= max_retries) → dead-letter (FAILED), não loopa.
    store = InMemoryStore()
    rid = await _running_run(store, _T0)
    await store.set_state(rid, RunState.RUNNING, _T0, attempt=1)  # já re-tentou 1x
    agora = _T0 + timedelta(seconds=1200)
    mortos = await process_stall_watchdog(
        store, tenant="acme", now=agora, zombie_timeout_s=900.0,
        is_live=lambda _rid: False, max_retries=1,
    )
    assert mortos == [rid]
    run = next(r for r in await store.list_runs("acme", 10) if r.id == rid)
    assert run.state is RunState.FAILED  # dead-letter após o retry (não loopa)


async def test_watchdog_entregue_marca_done_nao_retenta() -> None:
    # #485: run mudo há > limite MAS que JÁ entregou (branch/PR aberto) NÃO é zumbi — o motor
    # concluiu e só não sinalizou. O watchdog marca DONE (não re-enfileira/falha apesar do PR).
    store = InMemoryStore()
    rid = await _running_run(store, _T0)
    agora = _T0 + timedelta(seconds=1200)  # mudo além do limite

    async def _delivered(r: object) -> bool:
        return True  # simula PR aberto p/ a branch do run

    mortos = await process_stall_watchdog(
        store, tenant="acme", now=agora, zombie_timeout_s=900.0,
        is_live=lambda _rid: False, delivered=_delivered,
    )
    assert mortos == []  # NÃO reclamado (não re-enfileira nem dead-letter)
    run = next(r for r in await store.list_runs("acme", 10) if r.id == rid)
    assert run.state is RunState.DONE  # entregue → DONE (fluxo de PR assume)
    assert any("entregue" in e.text.lower() for e in await store.session_events(rid, 0, 50))


async def test_watchdog_nao_entregue_ainda_retenta() -> None:
    # controle: mesmo cenário mas SEM entrega → mantém o self-heal (re-enfileira).
    store = InMemoryStore()
    rid = await _running_run(store, _T0)
    agora = _T0 + timedelta(seconds=1200)

    async def _delivered(r: object) -> bool:
        return False

    mortos = await process_stall_watchdog(
        store, tenant="acme", now=agora, zombie_timeout_s=900.0,
        is_live=lambda _rid: False, delivered=_delivered,
    )
    assert mortos == [rid]
    run = next(r for r in await store.list_runs("acme", 10) if r.id == rid)
    assert run.state is RunState.QUEUED and run.attempt == 1  # self-heal preservado


async def test_watchdog_poupa_run_vivo_e_sessao_viva() -> None:
    store = InMemoryStore()
    recente = await _running_run(store, _T0, issue="7")  # pouca atividade atrás → não é zumbi
    vivo_hub = await _running_run(store, _T0 - timedelta(hours=1), issue="8")  # velho MAS no hub
    agora = _T0 + timedelta(seconds=120)  # só 2min p/ o recente
    mortos = await process_stall_watchdog(
        store, tenant="acme", now=agora, zombie_timeout_s=900.0,
        is_live=lambda rid: rid == vivo_hub,  # #8 tem sessão viva no hub → pular
    )
    assert mortos == []  # nenhum morto: um é recente, o outro está vivo no hub
    estados = {r.id: r.state for r in await store.list_runs("acme", 10)}
    assert estados[recente] is RunState.RUNNING and estados[vivo_hub] is RunState.RUNNING


async def test_run_periodic_stops_after_ticks() -> None:
    stop = asyncio.Event()
    count = {"n": 0}

    async def tick() -> None:
        count["n"] += 1
        if count["n"] >= 3:
            stop.set()

    await run_periodic(tick, 0.0, stop)
    assert count["n"] == 3


async def test_run_periodic_survives_failing_tick() -> None:
    stop = asyncio.Event()
    count = {"n": 0}

    async def tick() -> None:
        count["n"] += 1
        if count["n"] >= 2:
            stop.set()
            return
        raise RuntimeError("boom")  # não deve derrubar o laço

    await run_periodic(tick, 0.0, stop)
    assert count["n"] == 2


class _FakeChannel:
    def __init__(self, msgs: list[InboundMessage]) -> None:
        self._msgs = msgs
        self.sent: list[OutboundMessage] = []
        self.cursor: str | None = None
        self.polled_with: str | None = None

    async def poll(self) -> Ok[list[InboundMessage]]:
        self.polled_with = self.cursor  # registra o cursor usado no poll
        self.cursor = "42"  # simula avanço do canal
        return Ok(self._msgs)

    async def send(self, msg: OutboundMessage) -> Ok[str]:
        self.sent.append(msg)
        return Ok("1")


async def test_poll_tick_refines_new_and_clarifies_unrouted() -> None:
    store = InMemoryStore()
    msgs = [
        InboundMessage(
            tenant="acme", chat_id="5", user_id="u1", kind=MessageKind.TEXT,
            text="nova feature", message_id="1",
        ),
        InboundMessage(
            tenant="acme", chat_id="6", user_id="u1", kind=MessageKind.TEXT,
            text="1", message_id="2", reply_to_message_id="999",
        ),
    ]
    channel = _FakeChannel(msgs)
    await poll_tick(
        channel, store, repo="acme/app",
        gateway=StubModelGateway(), transcriber=StubTranscriber(), now=lambda: _T0,
    )
    # 1ª msg -> refino PROPÕE (1 pergunta no outbox); 2ª -> reply desconhecido -> esclarecimento
    assert len(await store.pending_effects(10)) == 1
    assert len(channel.sent) == 1
    assert "reply" in channel.sent[0].text


async def test_poll_tick_persists_and_resumes_cursor() -> None:
    # D30: o cursor é salvo no store; no "restart" (canal novo) poll_tick retoma de onde parou
    store = InMemoryStore()
    kw = dict(
        repo="acme/app", gateway=StubModelGateway(), transcriber=StubTranscriber(),
        now=lambda: _T0, tenant="acme",
    )
    await poll_tick(_FakeChannel([]), store, **kw)  # type: ignore[arg-type]
    assert await store.get_channel_offset("acme", "telegram") == 42  # salvou o cursor avançado
    ch2 = _FakeChannel([])  # novo canal (restart) começa zerado
    await poll_tick(ch2, store, **kw)  # type: ignore[arg-type]
    assert ch2.polled_with == "42"  # retomou do store, não do zero


def test_engine_auth_error_distingue_erro_de_auth_de_conteudo() -> None:
    # #455: refino sem corpo + erro de auth do motor → FAILED (não "concluído"/"proposta emitida").
    from roboto.app.loops import _engine_auth_error

    assert _engine_auth_error(
        "Failed to authenticate. API Error: 401 OAuth access token has expired. "
        "Re-authenticate to continue."
    )
    assert _engine_auth_error("OAuth token revoked. Please log in again or contact your admin")
    # conteúdo LEGÍTIMO que menciona oauth/401 NÃO é erro de auth (sem bare '401'/'oauth')
    assert not _engine_auth_error("A issue trata do fluxo OAuth e do erro 401 na borda do login")
    assert not _engine_auth_error("## Contexto\nblah\n## Critérios de aceite\n- [ ] x")
