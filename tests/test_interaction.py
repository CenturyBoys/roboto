"""Session + interaction no InMemoryStore (determinístico; base do D24)."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.orchestrator.model import (
    Engine,
    GithubEvent,
    InteractionKind,
    InteractionStatus,
)
from roboto.orchestrator.store import InMemoryStore

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _event() -> GithubEvent:
    return GithubEvent(
        tenant="acme", repo="acme/app", issue_id="1", agent="impl", idempotency_key="k1"
    )


async def test_session_native_mapping() -> None:
    store = InMemoryStore()
    run, _ = await store.insert_run_if_absent(_event(), _T0)
    session = await store.create_session("acme", run.id, Engine.CODEX, _T0)
    assert session.native_session_id is None
    await store.set_native_session(session.id, "nat", _T0)
    assert store._sessions[session.id].native_session_id == "nat"


async def test_interaction_routing_and_first_wins() -> None:
    store = InMemoryStore()
    run, _ = await store.insert_run_if_absent(_event(), _T0)
    interaction = await store.create_interaction(
        "acme", run.id, InteractionKind.QUESTION, "qual persistência?", ["a", "b"], _T0
    )
    await store.set_interaction_message_id(interaction.id, "m1")

    found = await store.get_interaction_by_message_id("acme", "m1")
    assert found is not None
    assert found.id == interaction.id
    assert await store.get_interaction_by_message_id("acme", "nope") is None

    assert await store.answer_interaction(interaction.id, "a", "u1", _T0) is True
    assert await store.answer_interaction(interaction.id, "b", "u2", _T0) is False
    answered = store._interactions[interaction.id]
    assert answered.status is InteractionStatus.ANSWERED
    assert answered.answer == "a"
    assert answered.answered_by == "u1"
    assert await store.pending_interactions("acme", 10) == []


def test_interaction_qa_events_par_pergunta_resposta() -> None:
    from roboto.orchestrator.store import interaction_qa_events

    evs = interaction_qa_events("aprova git push?", "sim")
    assert [e[0] for e in evs] == ["message", "user"]  # kind: agente, humano
    assert [e[2] for e in evs] == ["worker", "human"]  # author
    assert "aprova git push?" in evs[0][1] and evs[1][1] == "sim"


async def test_interacao_respondida_vira_balao_na_timeline() -> None:
    # #567: a aprovação (pergunta + resposta) que o humano fez fica SALVA no feed (session_event),
    # p/ aparecer no thread-por-issue como balões — não só no card efêmero da execução.
    store = InMemoryStore()
    run, _ = await store.insert_run_if_absent(_event(), _T0)
    it = await store.create_interaction(
        "acme", run.id, InteractionKind.APPROVAL, "rodar git push?", [], _T0
    )
    assert await store.answer_interaction(it.id, "sim", "console", _T0) is True
    evs = await store.session_events(run.id, 0, 50)
    pergunta = next(e for e in evs if e.kind == "message" and "git push" in e.text)
    resposta = next(e for e in evs if e.kind == "user")
    assert pergunta.author == "worker"  # balão do agente
    assert resposta.author == "human" and resposta.text == "sim"  # balão humano


async def test_interacao_rejeitada_na_2a_resposta_nao_duplica_balao() -> None:
    # só a 1ª resposta aceita grava os balões; a 2ª (rejeitada pelo guard) não duplica
    store = InMemoryStore()
    run, _ = await store.insert_run_if_absent(_event(), _T0)
    it = await store.create_interaction(
        "acme", run.id, InteractionKind.APPROVAL, "deploy?", [], _T0
    )
    await store.answer_interaction(it.id, "sim", "u1", _T0)
    await store.answer_interaction(it.id, "nao", "u2", _T0)  # rejeitada
    evs = await store.session_events(run.id, 0, 50)
    assert sum(1 for e in evs if e.kind == "user") == 1  # 1 balão de resposta só
