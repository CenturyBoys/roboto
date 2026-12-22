from enum import StrEnum
from typing import Literal
import re


class FailureKind(StrEnum):
    """Classifica tipos conhecidos de falha baseados em mensagens de erro."""

    DIFF_VAZIO = "diff_vazio"
    CAP_DE_TOKENS = "cap_de_tokens"
    WORKTREE_COLISAO = "worktree_colisao"
    OAUTH = "oauth"
    GATE_REPO = "gate_repo"
    LEASE_EXPIRADO = "lease_expirado"
    DESCONHECIDO = "desconhecido"


def classifica_falha(error: str) -> FailureKind:
    """Classifica o tipo de falha baseado na mensagem de erro.

    Args:
        error: Mensagem de erro da falha

    Returns:
        FailureKind: Tipo categorizado da falha
    """
    if re.search(r"empty|vazio|no diff", error, re.IGNORECASE):
        return FailureKind.DIFF_VAZIO
    elif re.search(r"cap|token limit|limite de tokens", error, re.IGNORECASE):
        return FailureKind.CAP_DE_TOKENS
    elif re.search(r"worktree|colisão", error, re.IGNORECASE):
        return FailureKind.WORKTREE_COLISAO
    elif re.search(r"oauth|auth", error, re.IGNORECASE):
        return FailureKind.OAUTH
    elif re.search(r"gate|repo", error, re.IGNORECASE):
        return FailureKind.GATE_REPO
    elif re.search(r"lease|expired|expirado", error, re.IGNORECASE):
        return FailureKind.LEASE_EXPIRADO
    else:
        return FailureKind.DESCONHECIDO
