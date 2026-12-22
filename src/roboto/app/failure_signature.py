"""Classificador de assinatura de falha (issue #477 — laço de post-mortem).

Função pura: recebe o campo ``error`` de um ``DeadLetter`` e devolve o ``FailureKind``
correspondente. Regras determinísticas (regex) — sem LLM, testável sem banco nem rede.

Os padrões cobrem os 6 tipos conhecidos da análise pós-mortem de 2026-12-20
(33 % diff-vazio, 24 % cap-de-tokens, 12 % worktree, 10 % OAuth, +2 menores).
"""

from __future__ import annotations

import re
from enum import StrEnum


class FailureKind(StrEnum):
    """Assinatura canônica de uma família de falha no fleet."""

    diff_vazio = "diff_vazio"
    cap_de_tokens = "cap_de_tokens"
    worktree_colisao = "worktree_colisao"
    oauth = "oauth"
    gate_repo = "gate_repo"
    lease_expirado = "lease_expirado"
    desconhecido = "desconhecido"


# Cada entrada: (kind, regex compilado). Testados em ordem; a 1ª correspondência vence.
# O uso de re.IGNORECASE cobre variações de capitalização do stack-trace.
_REGRAS: list[tuple[FailureKind, re.Pattern[str]]] = [
    (
        FailureKind.diff_vazio,
        re.compile(
            r"empty diff|diff.{0,20}vazi|no changes? to commit|nothing to commit",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.cap_de_tokens,
        re.compile(
            r"context.{0,30}length|token.{0,20}limit|max_tokens|rate.?limit|"
            r"exceeded.{0,30}token|token.{0,20}quota|cap.{0,10}tokens|"
            r"output length|context window",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.worktree_colisao,
        re.compile(
            r"worktree|already checked out|branch.*already|"
            r"fatal: .{0,40}checkout|checkout.{0,30}failed",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.oauth,
        re.compile(
            r"oauth|401 unauthorized|403 forbidden|bad credentials|"
            r"authentication.{0,20}fail|token.{0,20}invalid|"
            r"invalid_grant|access_denied",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.gate_repo,
        re.compile(
            r"ruff|mypy|pytest|typecheck|lint.{0,20}fail|check.{0,20}fail|"
            r"ci.{0,20}fail|test.{0,20}fail|gate.{0,20}red|verification.{0,20}fail",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.lease_expirado,
        re.compile(
            r"lease.{0,20}expir|lease.{0,20}venc|lease_until|"
            r"watchdog|zumbi|zombie|abandoned",
            re.IGNORECASE,
        ),
    ),
]


def classifica_falha(error: str) -> FailureKind:
    """Devolve o ``FailureKind`` que melhor descreve ``error``.

    Determinístico: regex em ordem de prioridade; ``desconhecido`` quando nenhuma casa.
    """
    for kind, padrao in _REGRAS:
        if padrao.search(error):
            return kind
    return FailureKind.desconhecido
