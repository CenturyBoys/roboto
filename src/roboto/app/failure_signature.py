"""Classificador de ASSINATURA de falha (#477): converte o campo ``error`` de um ``DeadLetter`` num
``FailureKind`` via regex DETERMINÍSTICAS — sem LLM, sem banco, sem rede.

Cobre os 6 padrões recorrentes que a análise da sessão 2026-12-20 levantou (diff-vazio, cap de
tokens, colisão de worktree, OAuth, gate do repo, lease expirado) + ``desconhecido``. É a peça 1 do
laço de post-mortem; o agregador (``app/postmortem``) usa isto p/ agrupar as dead-letters.

Obs.: distinto de ``fleet_health.categorize_failure`` — aquele rotula o display de saúde (#476);
este é a assinatura canônica do post-mortem (kinds próprios: ``cap_de_tokens``/``lease_expirado``) e
alimenta a emissão de tarefa de harness.
"""

from __future__ import annotations

import re
from enum import StrEnum


class FailureKind(StrEnum):
    """Assinatura canônica de uma categoria de falha recorrente da frota."""

    diff_vazio = "diff_vazio"
    cap_de_tokens = "cap_de_tokens"
    worktree_colisao = "worktree_colisao"
    oauth = "oauth"
    gate_repo = "gate_repo"
    lease_expirado = "lease_expirado"
    desconhecido = "desconhecido"


# Ordem IMPORTA: a 1ª regex que casar vence (guard clauses em sequência). Padrões ancorados nos
# erros reais observados; mantê-los específicos evita falso-positivo no ``desconhecido``.
_REGRAS: list[tuple[FailureKind, re.Pattern[str]]] = [
    (
        FailureKind.diff_vazio,
        re.compile(r"diff\s+vazio|empty\s+diff|no\s+diff|não\s+editou\s+nada", re.IGNORECASE),
    ),
    (
        FailureKind.cap_de_tokens,
        re.compile(
            r"context\s+length|token[s]?\s+(limit|budget|cap|quota|exceeded)|max_tokens|"
            r"in_flight_budget|rate.?limit|prompt\s+too\s+long|402\b",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.worktree_colisao,
        re.compile(
            r"worktree|already\s+checked\s+out|already\s+exists|checkout\s+conflict|"
            r"workdir.*sujo",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.oauth,
        re.compile(
            r"oauth|unauthorized|revoked|bad\s+credentials|authentication\s+failed|"
            r"401\b|invalid\s+token|token\s+(expired|invalid)",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.gate_repo,
        re.compile(
            r"gate.?repo|não[\-\s]?rastreado|not\s+tracked|repo(sitory)?\s+"
            r"(not\s+found|forbidden|blocked)|permission\s+to\s+.*denied|403\b",
            re.IGNORECASE,
        ),
    ),
    (
        FailureKind.lease_expirado,
        re.compile(
            r"lease\s+(expired|expirado|timeout)|lease_until|claim\s+expired|"
            r"lock\s+(expired|timeout)|zumbi|zombie|idle.?timeout",
            re.IGNORECASE,
        ),
    ),
]


def classifica_falha(error: str) -> FailureKind:
    """Devolve o ``FailureKind`` que melhor descreve ``error`` (1ª regex que casar; senão
    ``desconhecido``). Função PURA — sem I/O, sem LLM; testável em isolamento."""
    texto = error or ""
    for kind, padrao in _REGRAS:
        if padrao.search(texto):
            return kind
    return FailureKind.desconhecido
