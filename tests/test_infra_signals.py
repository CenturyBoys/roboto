"""Cap de correct: reset por ASSINATURA de erro (#652) — teimosia × progresso (erro novo)."""

from __future__ import annotations

from roboto.app.infra_signals import (
    NAO_TENTATIVA_SINAIS,
    cap_streak,
    correct_error_signature,
)

_INFRA = NAO_TENTATIVA_SINAIS


def test_signature_por_gate() -> None:
    assert correct_error_signature("🚩 barrou no doc-sync: falta doc") == "doc-sync"
    assert correct_error_signature("check:i18n falhou: chave X") == "check:i18n"
    assert correct_error_signature("tsc error TS2307 cannot find module") == "tsc"


def test_signature_por_codigo_de_erro() -> None:
    assert correct_error_signature("prisma P2021: table does not exist") in ("p2021",)


def test_streak_mesmo_erro_conta_tudo() -> None:
    # 3 falhas no MESMO gate (doc-sync) = teimosia → cap conta 3.
    runs = [("failed", "doc-sync falhou")] * 3
    assert cap_streak(runs, _INFRA) == 3


def test_streak_erro_novo_reseta() -> None:
    # doc-sync, doc-sync, i18n → o último erro é NOVO (progresso) → streak = 1 (só o i18n).
    runs = [("failed", "doc-sync"), ("failed", "doc-sync"), ("failed", "check:i18n falhou")]
    assert cap_streak(runs, _INFRA) == 1


def test_streak_correct_done_reseta() -> None:
    # falhou, falhou, DONE (progresso real) → streak = 0 (o done quebra).
    runs = [("failed", "doc-sync"), ("failed", "doc-sync"), ("done", "")]
    assert cap_streak(runs, _INFRA) == 0


def test_streak_infra_nao_conta_nem_quebra() -> None:
    # doc-sync, INFRA(worktree), doc-sync → infra pulada; os 2 doc-sync contam (mesma assinatura).
    runs = [
        ("failed", "doc-sync"),
        ("failed", "git checkout falhou: already used by worktree"),
        ("failed", "doc-sync de novo"),
    ]
    assert cap_streak(runs, _INFRA) == 2


def test_streak_escalada_nao_conta() -> None:
    # "bound de correção" (a própria escalada) não é tentativa → pulada.
    runs = [("failed", "doc-sync"), ("failed", "🚩 bound de correção (3) atingido")]
    assert cap_streak(runs, _INFRA) == 1


def test_streak_pendentes_contam() -> None:
    # runs despachados mas ainda sem desfecho (queued/running) contam como tentativa (compat #614).
    runs = [("queued", ""), ("queued", ""), ("running", "")]
    assert cap_streak(runs, _INFRA) == 3


def test_streak_vazio() -> None:
    assert cap_streak([], _INFRA) == 0
