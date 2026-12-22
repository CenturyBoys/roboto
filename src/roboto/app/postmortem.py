from dataclasses import dataclass
from datetime import datetime
from typing import List

from roboto.result import Result

from .failure_signature import FailureKind
from ..orchestrator.model import DeadLetter


@dataclass(frozen=True)
class FalhaPorAssinatura:
    kind: FailureKind
    contagem: int
    exemplos: List[DeadLetter]


async def agregar_falhas(store, tenant, janela: datetime) -> List[FalhaPorAssinatura]:
    """Agrega falhas ocorridas em uma janela temporal.

    Args:
        store: Store para consultar as falhas
        tenant: Tenant das falhas
        janela: Data inicial da janela

    Returns:
        List[FalhaPorAssinatura]: Lista de falhas agregadas
    """
    falhas = await store.list_dead_letter(tenant)
    # Filtra falhas dentro da janela
    falhas_na_janela = [f for f in falhas if f.created_at >= janela]
    # Agrupa por tipo de falha
    agrupadas = {}
    for f in falhas_na_janela:
        kind = classifica_falha(f.error)
        if kind not in agrupadas:
            agrupadas[kind] = []
        agrupadas[kind].append(f)
    # Ordena por frequência decrescente
    return [
        FalhaPorAssinatura(kind=k, contagem=len(v), exemplos=v[:3])
        for k, v in sorted(agrupadas.items(), key=lambda x: len(x[1]), reverse=True)
    ]


async def emitir_tarefas_postmortem(
    candidatos: List[FalhaPorAssinatura],
    github,
    repo,
    gerente_callback
) -> Result[None, str]:
    """Emite issues de post-mortem para falhas acima do limiar.

    Args:
        candidatos: Falhas agregadas
        github: Cliente GitHub
        repo: Repositório target
        gerente_callback: Callback para notificar o gerente

    Returns:
        Result[None, str]: Resultado da operação
    """
    # Implementar lógica de emissão de issues
    pass
