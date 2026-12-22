"""Classificador de assinatura de falha (#477): regex determinística, sem LLM/banco."""

from __future__ import annotations

from roboto.app.failure_signature import FailureKind, classifica_falha


def test_cobre_os_6_padroes_conhecidos() -> None:
    casos = {
        "motor não editou nada (diff vazio vs base)": FailureKind.diff_vazio,
        "API Error: 402 in_flight_budget exhausted — token budget": FailureKind.cap_de_tokens,
        "fatal: worktree already exists at /work/acme/app": FailureKind.worktree_colisao,
        "401 Unauthorized: oauth token revoked by provider": FailureKind.oauth,
        "Permission to CenturyBoys/roboto.git denied to arenavalendo (403)": FailureKind.gate_repo,
        "watchdog: run RUNNING sem evento — lease expirado (zumbi)": FailureKind.lease_expirado,
    }
    for erro, esperado in casos.items():
        assert classifica_falha(erro) is esperado, erro


def test_desconhecido_quando_nao_casa() -> None:
    assert classifica_falha("algo totalmente inesperado sem padrão") is FailureKind.desconhecido
    assert classifica_falha("") is FailureKind.desconhecido


def test_ordem_diff_vazio_vence_antes_de_outros() -> None:
    # guard clause: a 1ª regex que casar vence (determinístico, sem ambiguidade)
    assert classifica_falha("empty diff") is FailureKind.diff_vazio


def test_context_length_e_cap_de_tokens() -> None:
    assert classifica_falha("context length exceeded: 128000 tokens") is FailureKind.cap_de_tokens
