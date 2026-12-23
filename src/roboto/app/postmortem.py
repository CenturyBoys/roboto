"""Agregador + emissor do laço de POST-MORTEM (#477): "aprender das próprias falhas".

Fecha o laço falha→análise→tarefa SEM LLM: lê as ``dead_letter`` do tenant numa janela, classifica
cada uma por :class:`FailureKind` (``app/failure_signature``), agrupa por assinatura e, p/ cada
assinatura RECORRENTE (>= limiar), abre UMA issue de harness (idempotente) + grava um ``MemoryFact``
no second brain. Determinístico — o tick em ``app/loops.process_postmortem_tick`` o aciona.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from roboto.app.failure_signature import FailureKind, classifica_falha
from roboto.orchestrator.model import DeadLetter
from roboto.result import Ok

if TYPE_CHECKING:
    from roboto.issues.port import IssueProvider
    from roboto.orchestrator.store import Store

# assinaturas que o GERENTE já sabe resolver (ver manager_takeover) → notifica além de abrir issue.
_GERENTE_RESOLVE = frozenset({FailureKind.cap_de_tokens, FailureKind.worktree_colisao})


@dataclass(frozen=True)
class FalhaPorAssinatura:
    """Uma assinatura de falha agregada na janela: quantas vezes e até 3 exemplos p/ evidência."""

    kind: FailureKind
    contagem: int
    exemplos: tuple[DeadLetter, ...]  # até 3 dead-letters representativas


async def agregar_falhas(
    store: Store, tenant: str, janela: timedelta, *, agora: datetime, limiar_minimo: int = 3,
) -> list[FalhaPorAssinatura]:
    """Lê as dead-letters do ``tenant`` na ``janela``, classifica por assinatura e devolve a lista
    AGREGADA ordenada por frequência decrescente. Só lê o store; sem LLM. O ``limiar`` não
    filtra aqui — o chamador separa os candidatos com :func:`candidatos_acima` (mantém a agregação
    completa observável)."""
    desde = agora - janela
    itens = await store.list_dead_letter(tenant)
    por_kind: dict[FailureKind, list[DeadLetter]] = {}
    for d in itens:
        if d.created_at < desde:
            continue
        por_kind.setdefault(classifica_falha(d.error), []).append(d)
    grupos = [
        FalhaPorAssinatura(kind=k, contagem=len(ds), exemplos=tuple(ds[:3]))
        for k, ds in por_kind.items()
    ]
    grupos.sort(key=lambda g: g.contagem, reverse=True)
    return grupos


def candidatos_acima(
    grupos: list[FalhaPorAssinatura], limiar_minimo: int
) -> list[FalhaPorAssinatura]:
    """Os grupos que viram TAREFA: contagem >= limiar. ``desconhecido`` NÃO vira tarefa — é ruído
    não-acionável (não há causa-raiz nomeada p/ corrigir no harness)."""
    return [
        g for g in grupos
        if g.contagem >= limiar_minimo and g.kind is not FailureKind.desconhecido
    ]


def _dias(janela: timedelta) -> int:
    return max(1, round(janela.total_seconds() / 86400))


def titulo_postmortem(cand: FalhaPorAssinatura, janela: timedelta) -> str:
    """Título canônico (estável) — a idempotência depende dele bater entre ticks."""
    return f"[post-mortem] {cand.contagem} ocorrências de {cand.kind} em {_dias(janela)}d"


def _corpo_postmortem(cand: FalhaPorAssinatura, janela: timedelta) -> str:
    linhas = [
        f"Laço de post-mortem (#477): **{cand.contagem}** falhas com assinatura "
        f"`{cand.kind}` nos últimos {_dias(janela)} dia(s).",
        "",
        "## Evidência (até 3 exemplos)",
    ]
    for d in cand.exemplos:
        linhas.append(
            f"- dead-letter #{d.id} ({d.source} #{d.ref_id}, {d.created_at:%Y-%m-%d %H:%M}): "
            f"`{d.error[:160]}`"
        )
    linhas += [
        "",
        "Gerado DETERMINISTICAMENTE pelo laço de post-mortem (sem LLM). Corrija a **causa** no "
        "harness — não a ocorrência individual.",
    ]
    return "\n".join(linhas)


async def emitir_tarefas_postmortem(
    candidatos: list[FalhaPorAssinatura],
    github: IssueProvider,
    store: Store,
    *,
    tenant: str,
    repo: str,
    janela: timedelta,
    now: datetime,
    gerente_callback: Callable[[FalhaPorAssinatura], Awaitable[None]] | None = None,
) -> list[int]:
    """Para cada candidato: (1) IDEMPOTENTE — pula se já há issue ABERTA de mesmo título; (2) abre
    UMA issue de harness; (3) grava um ``MemoryFact`` (kind=fato, ref=nº da issue); (4) chama o
    ``gerente_callback`` só nas assinaturas que o gerente resolve. Devolve os números criados."""
    abertas = await github.list_open_issues_full(repo, limit=200)
    titulos_abertos = {i.title for i in abertas.value} if isinstance(abertas, Ok) else set()
    criadas: list[int] = []
    for cand in candidatos:
        titulo = titulo_postmortem(cand, janela)
        if titulo in titulos_abertos:
            continue  # idempotência: assinatura já tem issue aberta → não reabre
        corpo = _corpo_postmortem(cand, janela)
        res = await github.create_issue(repo, titulo, corpo)
        if not isinstance(res, Ok):
            continue  # falha ao criar → tenta no próximo tick (idempotente)
        numero = res.value.id.number
        criadas.append(numero)
        await store.remember(
            tenant, corpo, kind="fato", ref=str(numero), now=now, unique_by_ref=True,
        )
        if gerente_callback is not None and cand.kind in _GERENTE_RESOLVE:
            await gerente_callback(cand)
    return criadas
