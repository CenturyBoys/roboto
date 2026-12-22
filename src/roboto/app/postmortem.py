"""Laço de post-mortem determinístico (issue #477): agrega dead-letters, classifica falhas por
assinatura e emite tarefas de harness para os padrões recorrentes.

Três peças independentes:
- ``agregar_falhas`` — consulta o store, classifica cada item via ``FailureKind``, agrupa por
  assinatura e ordena por frequência decrescente.
- ``emitir_tarefas_postmortem`` — para cada candidato acima do limiar, abre uma issue de harness
  (idempotente), grava um ``MemoryFact`` e chama o gerente nos padrões conhecidos por ele.

Sem LLM. Sem migration nova. Os campos de ``dead_letter`` já bastam (kind, error, attempts,
created_at).

Convenção Result (D1): toda operação com I/O retorna ``Result[T, Error]``; erros não propagam como
exceção para o chamador — ele decide se ignorar, logar ou escalar.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from roboto.app.failure_signature import FailureKind, classifica_falha
from roboto.orchestrator.model import DeadLetter, Error
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

log = logging.getLogger(__name__)

# 3 exemplos são suficientes para o humano/gerente diagnosticar o padrão sem sobrecarregar o
# corpo da issue — mais do que isso não acrescenta sinal, só ruído (GitHub trunca bodies grandes).
_MAX_EXEMPLOS = 3

# Assinaturas que o gerente já sabe resolver (ver manager_takeover_prompt em manager.py:50).
_KINDS_PARA_GERENTE: frozenset[FailureKind] = frozenset(
    {FailureKind.cap_de_tokens, FailureKind.worktree_colisao}
)


@dataclass(frozen=True)
class FalhaPorAssinatura:
    """Grupo de dead-letters com a mesma assinatura de falha."""

    kind: FailureKind
    contagem: int
    exemplos: list[DeadLetter]  # até _MAX_EXEMPLOS


class _PostmortemGithub(Protocol):
    """Porta mínima de issue usada pelo laço de post-mortem."""

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Any], Error]: ...

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[Any, Error]: ...


async def agregar_falhas(
    store: Store,
    tenant: str,
    janela: timedelta,
    *,
    agora: datetime | None = None,
    limiar_minimo: int = 3,
) -> Result[tuple[list[FalhaPorAssinatura], list[FalhaPorAssinatura]], Error]:
    """Consulta dead-letters do ``tenant`` dentro de ``janela``, classifica cada um e agrupa por
    ``FailureKind`` ordenado por frequência decrescente.

    Devolve ``Ok((todos_grupos, candidatos_acima_do_limiar))``.
    ``candidatos_acima_do_limiar`` contém apenas os grupos com ``contagem >= limiar_minimo``.
    Devolve ``Err`` se a consulta ao store falhar.

    A janela é **deslizante** a partir de ``agora`` (padrão: ``datetime.now(UTC)``). Isso é
    intencional: se o daemon ficou inativo por mais tempo que ``janela``, ao reiniciar ele analisa
    apenas os ``janela`` dias mais recentes — sem acumular estado de "último run", sem migration
    extra. Perde os dias anteriores à janela, mas o próximo tick recupera o presente limpo.
    """
    momento = agora if agora is not None else datetime.now(UTC)
    limite_inferior = momento - janela

    try:
        itens = await store.list_dead_letter(tenant)
    except Exception as exc:
        return Err(Error("store", f"list_dead_letter falhou: {exc}"))

    dentro_da_janela = [dl for dl in itens if dl.created_at >= limite_inferior]

    # agrupa por assinatura — classifica_falha é pura, nunca lança
    por_assinatura: dict[FailureKind, list[DeadLetter]] = {}
    for dl in dentro_da_janela:
        assinatura = classifica_falha(dl.error)
        por_assinatura.setdefault(assinatura, []).append(dl)

    todos_grupos = sorted(
        [
            FalhaPorAssinatura(
                kind=kind,
                contagem=len(dls),
                exemplos=dls[:_MAX_EXEMPLOS],
            )
            for kind, dls in por_assinatura.items()
        ],
        key=lambda g: -g.contagem,
    )

    candidatos_acima_do_limiar = [g for g in todos_grupos if g.contagem >= limiar_minimo]
    return Ok((todos_grupos, candidatos_acima_do_limiar))


def _titulo_postmortem(kind: FailureKind, contagem: int, janela: timedelta) -> str:
    dias = int(janela.total_seconds() // 86400)
    janela_str = f"{dias}d" if dias else f"{int(janela.total_seconds())}s"
    return f"[post-mortem] {contagem} ocorrências de {kind} em {janela_str}"


def _corpo_postmortem(candidato: FalhaPorAssinatura, janela: timedelta) -> str:
    dias = int(janela.total_seconds() // 86400)
    janela_str = f"{dias} dia(s)" if dias else f"{int(janela.total_seconds())} segundo(s)"
    linhas = [
        f"## Post-mortem automático: `{candidato.kind}`",
        "",
        f"**{candidato.contagem} ocorrências** nas últimas {janela_str}.",
        "",
        "### Exemplos (até 3)",
    ]
    for dl in candidato.exemplos:
        # trunca o campo error para não estourar o corpo da issue
        erro_truncado = dl.error[:300] + "…" if len(dl.error) > 300 else dl.error
        linhas.append(
            f"- **id={dl.id}** `{dl.kind}` tentativas={dl.attempts} "
            f"em {dl.created_at.isoformat()}\n"
            f"  > {erro_truncado}"
        )
    linhas += [
        "",
        "_Gerado pelo laço de post-mortem determinístico (issue #477)._",
    ]
    return "\n".join(linhas)


async def emitir_tarefas_postmortem(
    candidatos: list[FalhaPorAssinatura],
    github: _PostmortemGithub,
    repo: str,
    store: Store,
    tenant: str,
    janela: timedelta,
    agora: datetime,
    *,
    gerente_callback: Callable[[FalhaPorAssinatura], Awaitable[None]] | None = None,
) -> Result[list[int], Error]:
    """Para cada candidato acima do limiar:

    1. Verifica se já existe issue aberta com o mesmo título (idempotência).
    2. Abre uma issue de harness via ``github.create_issue``.
    3. Grava um ``MemoryFact`` com o número da issue no campo ``ref``.
    4. Chama ``gerente_callback`` se a assinatura for ``cap_de_tokens`` ou ``worktree_colisao``.

    Devolve ``Ok(numeros_das_issues_abertas_agora)`` ([] se tudo já existia).
    Falhas individuais (store/github/callback) são logadas e não interrompem os demais candidatos.
    Devolve ``Err`` apenas se uma falha impede completamente o processamento de todos os candidatos.
    """
    abertas_agora: list[int] = []

    # busca títulos já abertos para a idempotência — falha silenciosa: seguimos sem o check
    titulos_abertos: set[str] = set()
    lista = await github.list_open_issues_full(repo, limit=200)
    if isinstance(lista, Ok):
        for issue in lista.value:
            # Issue canônico tem .title; fallback para dict (mocks simples)
            titulo_existente = (
                issue.title if hasattr(issue, "title") else issue.get("title", "")
            )
            titulos_abertos.add(titulo_existente)
    else:
        # list_open_issues_full falhou: registra e segue sem cheque de duplicata — é melhor
        # criar duplicata do que perder a emissão de tarefa para um padrão crítico.
        log.warning(
            "postmortem: list_open_issues_full falhou (%s), prosseguindo sem dedup",
            lista.error,
        )

    for candidato in candidatos:
        titulo = _titulo_postmortem(candidato.kind, candidato.contagem, janela)

        # idempotência: não reabre se já existe issue aberta com o mesmo título
        if titulo in titulos_abertos:
            continue

        corpo = _corpo_postmortem(candidato, janela)
        criada = await github.create_issue(repo, titulo, corpo)
        if not isinstance(criada, Ok):
            # falha ao criar issue: loga e continua com os próximos candidatos
            log.warning(
                "postmortem: create_issue falhou para '%s' (%s), pulando candidato",
                titulo, criada.error,
            )
            continue

        numero_issue = criada.value.number
        abertas_agora.append(numero_issue)

        # grava MemoryFact com ref=número da issue recém-criada
        # falha não cancela a issue já aberta
        try:
            await store.remember(
                tenant,
                f"Post-mortem {candidato.kind}: {candidato.contagem} ocorrência(s) "
                f"→ issue #{numero_issue}",
                kind="fato",
                ref=str(numero_issue),
                now=agora,
            )
        except Exception as exc:
            log.warning(
                "postmortem: store.remember falhou para issue #%d (%s), "
                "issue foi aberta mas fact não gravado",
                numero_issue, exc,
            )

        if gerente_callback is not None and candidato.kind in _KINDS_PARA_GERENTE:
            try:
                await gerente_callback(candidato)
            except Exception as exc:
                log.warning(
                    "postmortem: gerente_callback falhou para kind=%s (%s), "
                    "demais candidatos seguem",
                    candidato.kind, exc,
                )

    return Ok(abertas_agora)
