"""Laço de post-mortem determinístico (issue #477).

Três peças independentes:
1. Agregação de dead-letters por assinatura de falha (``agregar_falhas``).
2. Emissão de issues de harness + MemoryFact para cada candidato acima do limiar
   (``emitir_tarefas_postmortem``).

Sem LLM — determinístico. O caller (``postmortem_tick`` em loops.py) orquestra as duas
funções com janela padrão de 7 dias e limiar padrão de 3.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from roboto.app.failure_signature import FailureKind, classifica_falha
from roboto.github.app import IssueRef
from roboto.orchestrator.model import DeadLetter, Error
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

# Kinds que o gerente já sabe resolver — aciona gerente_callback além de abrir issue.
_KINDS_PARA_GERENTE = frozenset({FailureKind.cap_de_tokens, FailureKind.worktree_colisao})

# Comprimento máximo do campo `error` truncado no corpo da issue (evita issues enormes).
_MAX_ERRO_CHARS = 300


@dataclass(frozen=True)
class FalhaPorAssinatura:
    """Resumo de uma família de falha num período."""

    kind: FailureKind
    contagem: int
    exemplos: list[DeadLetter]  # até 3 exemplos representativos


# Protocolo mínimo de GitHub necessário para o emissor: só ``create_issue`` e
# ``list_open_issues`` (idempotência). Injetável em testes sem implementação real.
class _Github(Protocol):
    async def create_issue(
        self, repo: str, title: str, body: str
    ) -> Result[IssueRef, Error]: ...

    async def list_open_issues(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]: ...


GerencteCallback = Callable[[FalhaPorAssinatura], Awaitable[None]]


async def agregar_falhas(
    store: Store,
    tenant: str,
    janela: timedelta,
    *,
    agora: datetime | None = None,
    limiar_minimo: int = 3,
) -> list[FalhaPorAssinatura]:
    """Agrega dead-letters do ``tenant`` dentro da ``janela`` e retorna lista ordenada por
    frequência decrescente, incluindo apenas itens com ``contagem >= limiar_minimo``.

    Determinístico: sem LLM. ``agora`` injetável para testes (default: UTC now).
    """
    momento = agora if agora is not None else datetime.now(tz=UTC)
    corte = momento - janela

    todos = await store.list_dead_letter(tenant)
    # filtra pela janela temporal
    dentro_da_janela = [dl for dl in todos if dl.created_at >= corte]

    # agrupa por kind de assinatura
    grupos: dict[FailureKind, list[DeadLetter]] = {}
    for dl in dentro_da_janela:
        kind = classifica_falha(dl.error)
        grupos.setdefault(kind, []).append(dl)

    # constrói FalhaPorAssinatura com até 3 exemplos, filtra pelo limiar e ordena
    candidatos: list[FalhaPorAssinatura] = [
        FalhaPorAssinatura(
            kind=kind,
            contagem=len(itens),
            exemplos=itens[:3],
        )
        for kind, itens in grupos.items()
        if len(itens) >= limiar_minimo
    ]
    candidatos.sort(key=lambda f: f.contagem, reverse=True)
    return candidatos


async def emitir_tarefas_postmortem(
    candidatos: list[FalhaPorAssinatura],
    github: _Github,
    repo: str,
    store: Store,
    tenant: str,
    janela: timedelta,
    *,
    agora: datetime | None = None,
    gerente_callback: GerencteCallback | None = None,
) -> Result[list[IssueRef], Error]:
    """Emite uma issue de harness por candidato acima do limiar (passado em ``candidatos``) e
    registra um ``MemoryFact`` com o número da issue criada.

    Idempotente: verifica se já existe issue aberta com o mesmo título antes de criar.
    Chama ``gerente_callback`` apenas para ``cap_de_tokens`` e ``worktree_colisao``.
    Devolve ``Ok(lista de IssueRef criadas)`` ou ``Err`` no primeiro erro de listagem.
    """
    momento = agora if agora is not None else datetime.now(tz=UTC)

    abertas = await github.list_open_issues(repo, limit=200)
    if isinstance(abertas, Err):
        return Err(abertas.error)

    titulos_abertos = {titulo for _num, titulo in abertas.value}

    criadas: list[IssueRef] = []
    for falha in candidatos:
        titulo = _titulo_issue(falha, janela)
        # idempotência: não reabre se já existe issue aberta com mesmo título
        if titulo in titulos_abertos:
            continue

        corpo = _corpo_issue(falha, janela)
        criada = await github.create_issue(repo, titulo, corpo)
        if isinstance(criada, Err):
            return Err(criada.error)

        ref = criada.value
        criadas.append(ref)

        # registra fato no second-brain (#477): a evidência agregada fica persistida
        await store.remember(
            tenant,
            f"[post-mortem] {falha.contagem} ocorrências de '{falha.kind}' "
            f"em {_janela_legivel(janela)} → issue #{ref.number} aberta em {ref.repo}.",
            kind="fato",
            ref=str(ref.number),
            now=momento,
        )

        if gerente_callback is not None and falha.kind in _KINDS_PARA_GERENTE:
            await gerente_callback(falha)

    return Ok(criadas)


# --- helpers privados ----------------------------------------------------------------


def _janela_legivel(janela: timedelta) -> str:
    dias = janela.days
    if dias == 1:
        return "1 dia"
    if dias > 0:
        return f"{dias} dias"
    horas = int(janela.total_seconds() // 3600)
    return f"{horas}h"


def _titulo_issue(falha: FalhaPorAssinatura, janela: timedelta) -> str:
    return (
        f"[post-mortem] {falha.contagem} ocorrências de {falha.kind} "
        f"em {_janela_legivel(janela)}"
    )


def _corpo_issue(falha: FalhaPorAssinatura, janela: timedelta) -> str:
    linhas = [
        f"## Post-mortem automático — `{falha.kind}`",
        "",
        f"**{falha.contagem} falha(s)** registradas nos últimos {_janela_legivel(janela)}.",
        "",
        "### Exemplos (até 3)",
        "",
    ]
    for dl in falha.exemplos:
        erro_truncado = dl.error[:_MAX_ERRO_CHARS]
        if len(dl.error) > _MAX_ERRO_CHARS:
            erro_truncado += "…"
        linhas += [
            f"- **ID {dl.id}** · kind `{dl.kind}` · tentativas `{dl.attempts}` "
            f"· criado em `{dl.created_at.isoformat()}`",
            "  ```",
            f"  {erro_truncado}",
            "  ```",
        ]
    linhas += [
        "",
        "---",
        "_Aberta automaticamente pelo laço de post-mortem (issue #477)._",
    ]
    return "\n".join(linhas)
