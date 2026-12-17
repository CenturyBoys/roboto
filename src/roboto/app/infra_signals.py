"""Assinaturas de FALHA DE INFRA de um run (worktree/disco/checkout).

Um correct run que morre no setup (antes de corrigir de fato) não é "teimosia" — não pode gastar o
cap de auto-correção, senão um bug de ambiente trava o PR p/ sempre. Estes marcadores identificam
esses runs pelo texto do evento de falha, num SÓ lugar (usado pelo ciclo e pelo poller). (#455)
"""

from __future__ import annotations

INFRA_FAIL_SINAIS = (
    "workspace isolado",        # "não preparei o workspace isolado: …"
    "already used by worktree",
    "usada por worktree",
    "No space left",
    "sem espaço",
    "git checkout falhou",
)
