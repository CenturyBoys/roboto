"""Saúde da frota (#476): núcleo determinístico — parados/humano, categorização, parcial."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roboto.app.fleet_health import (
    CAT_AUTH,
    CAT_DESCONHECIDA,
    CAT_DIFF_VAZIO,
    CAT_GATE_REPO,
    CAT_REVIEW_BLOCKER,
    CAT_WORKTREE,
    build_health_report,
    categorize_failure,
    format_health_summary,
)
from roboto.orchestrator.model import Run, RunState

_NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _run(rid: int, state: RunState, age_s: float) -> Run:
    return Run(
        id=rid, tenant="t", repo="o/r", issue_id=str(rid), agent="impl", state=state,
        attempt=0, idempotency_key=f"k{rid}",
        created_at=_NOW - timedelta(seconds=age_s), updated_at=_NOW - timedelta(seconds=age_s),
    )


# --- categorização (uma mensagem real por categoria mínima) ---


def test_categorize_cada_categoria() -> None:
    assert categorize_failure("motor não editou nada (diff vazio)") == CAT_DIFF_VAZIO
    assert categorize_failure("401 OAuth access token has expired") == CAT_AUTH
    assert categorize_failure("checkout: 'run-44' already used by worktree") == CAT_WORKTREE
    assert categorize_failure("🚩 Encerrado sem aprovação após 3 tentativas") == CAT_REVIEW_BLOCKER
    assert categorize_failure("barrou no doc-sync: falta doc") == CAT_GATE_REPO


def test_categorize_desconhecida() -> None:
    assert categorize_failure("algo bizarro que ninguém mapeou") == CAT_DESCONHECIDA
    assert categorize_failure("") == CAT_DESCONHECIDA


# --- parados × abaixo do limite ---


def test_run_acima_do_limite_e_parado() -> None:
    # running há 30min (limite 20min) → parado
    rep = build_health_report(
        [_run(1, RunState.RUNNING, 30 * 60)], now=_NOW, last_event_at={},
        pending_human_run_ids=frozenset(), failure_texts=[],
    )
    assert rep.rodando == 1 and len(rep.parados) == 1 and rep.parados[0].run_id == 1


def test_run_abaixo_do_limite_nao_parado() -> None:
    rep = build_health_report(
        [_run(1, RunState.RUNNING, 60)], now=_NOW, last_event_at={},
        pending_human_run_ids=frozenset(), failure_texts=[],
    )
    assert rep.rodando == 1 and rep.parados == []


def test_waiting_com_interacao_e_humano_nao_zumbi() -> None:
    # waiting há 10h (acima do limite) MAS com pergunta pendente → precisa de humano, não zumbi
    rep = build_health_report(
        [_run(7, RunState.WAITING, 10 * 60 * 60)], now=_NOW, last_event_at={},
        pending_human_run_ids=frozenset({7}), failure_texts=[],
    )
    assert rep.parados == [] and len(rep.precisam_humano) == 1


def test_run_terminal_nao_conta() -> None:
    rep = build_health_report(
        [_run(1, RunState.DONE, 99999), _run(2, RunState.FAILED, 99999)],
        now=_NOW, last_event_at={}, pending_human_run_ids=frozenset(), failure_texts=[],
    )
    assert rep.rodando == 0 and rep.parados == []


def test_last_event_at_tem_precedencia_sobre_updated_at() -> None:
    # updated_at antigo (parado), mas houve evento recente → NÃO é zumbi (está vivo)
    run = _run(1, RunState.RUNNING, 30 * 60)
    rep = build_health_report(
        [run], now=_NOW, last_event_at={1: _NOW - timedelta(seconds=30)},
        pending_human_run_ids=frozenset(), failure_texts=[],
    )
    assert rep.parados == []


# --- falhas por categoria + parcial + resumo ---


def test_falhas_por_categoria_conta() -> None:
    rep = build_health_report(
        [], now=_NOW, last_event_at={}, pending_human_run_ids=frozenset(),
        failure_texts=["diff vazio", "diff vazio", "401 oauth expired", "doc-sync falhou"],
    )
    assert rep.falhas_por_categoria == {CAT_DIFF_VAZIO: 2, CAT_AUTH: 1, CAT_GATE_REPO: 1}


def test_parcial_nao_mostra_zero() -> None:
    rep = build_health_report(
        [], now=_NOW, last_event_at={}, pending_human_run_ids=frozenset(),
        failure_texts=[], partial=True,
    )
    assert rep.parcial is True and rep.saudavel is False
    assert "PARCIAL" in format_health_summary(rep)


def test_resumo_saudavel() -> None:
    rep = build_health_report(
        [], now=_NOW, last_event_at={}, pending_human_run_ids=frozenset(), failure_texts=[],
    )
    assert rep.saudavel is True
    assert "saudável" in format_health_summary(rep)
