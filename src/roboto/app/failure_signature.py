"""Classificador de assinatura de falha (issue #477): converte o campo ``error`` de um
``DeadLetter`` num ``FailureKind`` via regex determinísticas — sem LLM, sem banco.

Os padrões cobrem os 6 tipos recorrentes identificados na sessão 2026-12-20
(33% diff-vazio, 24% cap de tokens, 12% worktree, 10% OAuth + gate_repo + lease).
"""

from __future__ import annotations

import re
from enum import StrEnum


class FailureKind(StrEnum):
    """Assinatura canônica de uma categoria de falha recorrente."""

    diff_vazio = "diff_vazio"
    cap_de_tokens = "cap_de_tokens"
    worktree_colisao = "worktree_colisao"
    oauth = "oauth"
    gate_repo = "gate_repo"
    lease_expirado = "lease_expirado"
    desconhecido = "desconhecido"


# Ordem importa: o primeiro padrão que casar vence (guard clauses em sequência).
# Exemplos reais de erro da sessão 2026-12-20 que motivaram cada padrão:
_REGRAS: list[tuple[FailureKind, re.Pattern[str]]] = [
    (
        # ex.: "diff vazio — motor não editou nada", "empty diff after patch"
        FailureKind.diff_vazio,
        re.compile(r"diff\s+vazio|empty\s+diff|no\s+diff|diff\s+is\s+empty", re.IGNORECASE),
    ),
    (
        # ex.: "context length exceeded: 128000 tokens", "max_tokens reached",
        #      "rate limit hit on token budget", "prompt too long for model window"
        FailureKind.cap_de_tokens,
        re.compile(
            r"context\s+length|token\s+(limit|budget|cap|quota)|max_tokens|"
            r"rate.?limit|too\s+many\s+tokens|tokens?\s+exceeded|"
            r"output\s+length\s+exceeded|prompt\s+too\s+long",
            re.IGNORECASE,
        ),
    ),
    (
        # ex.: "fatal: worktree already exists at /work/acme/app",
        #      "branch already checked out in another worktree"
        FailureKind.worktree_colisao,
        re.compile(
            r"worktree|checkout\s+conflict|branch\s+already\s+checked\s+out|"
            r"fatal:\s+.*already\s+exists|already\s+locked",
            re.IGNORECASE,
        ),
    ),
    (
        # ex.: "401 Unauthorized", "token revoked by provider",
        #      "authentication failed: bad credentials"
        FailureKind.oauth,
        re.compile(
            r"oauth|unauthorized|401\b|403\b.*token|token\s+(revoked|invalid|expired)|"
            r"bad\s+credentials|authentication\s+failed",
            re.IGNORECASE,
        ),
    ),
    (
        # ex.: "gate-repo: repository not found", "repo forbidden: access denied",
        #      "404 repo not found in provider"
        FailureKind.gate_repo,
        re.compile(
            r"gate.?repo|repo\s+(not\s+found|forbidden|blocked|inaccessible)|"
            r"repository\s+(not\s+found|access\s+denied)|404\b.*repo",
            re.IGNORECASE,
        ),
    ),
    (
        # ex.: "lease expired after 300s", "claim expired: lease_until passed",
        #      "watchdog dead-letter após timeout"
        FailureKind.lease_expirado,
        re.compile(
            r"lease\s+(expired|timeout|expirado)|lease_until|claim\s+expired|"
            r"lock\s+(expired|timeout)|watchdog.*dead.?letter",
            re.IGNORECASE,
        ),
    ),
]


def classifica_falha(error: str) -> FailureKind:
    """Devolve o ``FailureKind`` que melhor descreve ``error`` (primeira regex que casar).

    Função pura: sem I/O, sem LLM — testável em isolamento.
    """
    for kind, padrao in _REGRAS:
        if padrao.search(error):
            return kind
    return FailureKind.desconhecido
