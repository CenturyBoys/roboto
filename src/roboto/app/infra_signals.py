"""Assinaturas de um correct run que NÃO foi uma tentativa REAL de correção.

O cap de auto-correção conta TEIMOSIA (o motor corrigiu e mesmo assim não convergiu), não ruído. Um
run que morre no setup (worktree/disco/checkout) ANTES de corrigir, ou que só BATEU o próprio cap e
escalou (sem nunca corrigir), não pode gastar o cap — senão um bug de ambiente (ou a própria
escalada) trava o PR p/ sempre. Estes marcadores identificam esses runs pelo texto do evento de
falha, num SÓ lugar (usado pelo ciclo e pelo poller). (#455)
"""

from __future__ import annotations

NAO_TENTATIVA_SINAIS = (
    # falha de INFRA (morreu no setup, antes de corrigir)
    "workspace isolado",        # "não preparei o workspace isolado: …"
    "already used by worktree",
    "usada por worktree",
    "No space left",
    "sem espaço",
    "git checkout falhou",
    # cap que bateu em si mesmo: a escalada NÃO é tentativa (senão o cap se auto-alimenta)
    "bound de correção",
)
