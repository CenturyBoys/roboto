"""Driver de épico (fatia 3 do épico #322, orquestração autônoma).

Pega um ÉPICO como objetivo, lê o grafo das issues-filhas e **despacha as que estão PRONTAS** na
ordem das dependências; ao fechar uma, a próxima destrava. Determinismo-primeiro: o andar-no-DAG, o
"quem está pronto" e os tetos (WIP/dispatch) são CÓDIGO; quem IMPLEMENTA é a escada agêntica (fatia
1), e dependências faltantes já viraram issue pelo self-heal (fatia 2).

Primeira versão SEGURA: o driver só **despacha o próximo lote pronto** (respeitando WIP e runs
ativos). NÃO faz merge (gate humano continua) nem subdivide sozinho — fica como guarda-corpo das
próximas iterações. Re-rodar o driver pega o que destravou desde a última passada.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from roboto.app.deps import blocked_by, blocking_labels
from roboto.app.issue_graph import epic_parents, is_done_issue

# issue aberta crua: (número, título, corpo, labels, estado) — casa list_open_issues_full.
OpenIssue = tuple[int, str, str, list[str], str]

# "épico"/"epic" como PALAVRA no título — sinal ESTRUTURAL de que a filha é ELA MESMA um épico (→
# subdividir, não codar). NÃO usamos a heurística de corpo do breakdown (`is_epic(title, body)`):
# uma FOLHA que cita o épico pai em prosa + tem muitos checkboxes dava 2 sinais e vinha marcada como
# épico, então o driver a mandava p/ subdivisão e NUNCA implementava (ex.: #526, folha do #80).
_EPIC_TITLE = re.compile(r"\b[eé]pico\b|\bepic\b", re.IGNORECASE)


def _child_is_epic(title: str, labels: list[str]) -> bool:
    """A filha é ELA MESMA um épico (subdividir, não implementar)? Sinal estrutural e barato:
    label `epic`, ou "épico"/"epic" no TÍTULO. Determinismo primeiro — não lê prosa do corpo."""
    if any((lab or "").strip().lower() == "epic" for lab in labels):
        return True
    return bool(_EPIC_TITLE.search(title or ""))


@dataclass(frozen=True)
class EpicChild:
    number: int
    deps: list[int]  # #N de que depende ("Depende de #N")
    blocked: bool  # tem label de bloqueio (status:blocked)
    is_epic: bool = False  # a própria filha é um ÉPICO → subdividir, não implementar


@dataclass(frozen=True)
class EpicPlan:
    epic: int
    ready: list[int] = field(default_factory=list)  # prontas p/ despachar AGORA
    waiting: list[int] = field(default_factory=list)  # esperando (label ou dep aberta)
    to_subdivide: list[int] = field(default_factory=list)  # filhas que são épico → subdividir
    total: int = 0  # total de filhas abertas do épico


def ready_issues(children: list[EpicChild], open_numbers: set[int]) -> list[int]:
    """Filhas PRONTAS: não-bloqueadas por label e com TODAS as deps resolvidas (dep resolvida = não
    está mais ABERTA — fechou/mergeou). ``children`` já vêm abertas (vindas da lista de abertas)."""
    return [
        c.number
        for c in children
        if not c.blocked and all(d not in open_numbers for d in c.deps)
    ]


def plan_epic(
    epic: int, open_issues: list[OpenIssue], index_children: frozenset[int] = frozenset()
) -> EpicPlan:
    """Puro: a partir das issues ABERTAS, acha as filhas do ``epic`` e separa PRONTAS de ESPERANDO.
    Dep já fechada não aparece nas abertas → conta como resolvida.

    Uma issue é filha do épico se cita ``"Parte do épico #N"`` no corpo **OU** está no índice do
    breakdown (``index_children``, linhas ``- [ ] #N — …`` postadas no épico). Antes só o marcador
    do corpo contava — uma filha refinada que o perdeu (ou nunca ganhou) ficava ÓRFÃ do driver e
    nunca era implementada, embora o epic-closing (que lê o índice) a contasse e segurasse o épico
    aberto pra sempre. Agora as duas rotinas enxergam o MESMO conjunto de filhas."""
    open_numbers = {n for n, *_ in open_issues}
    # issues `status:done` (feitas) que o GitHub ainda não FECHOU: contam como RESOLVIDAS. Sem isto,
    # uma filha concluída por no-op ("já revalidado/feito") seguia aberta e BLOQUEAVA os dependentes
    # pra sempre — travando o épico inteiro (#663 esperava #659-662, todas status:done+open). (#455)
    done_numbers = {n for (n, _t, _b, labels, _s) in open_issues if is_done_issue(labels)}
    unresolved = open_numbers - done_numbers  # dep bloqueia só se aberta E NÃO feita
    children = [
        EpicChild(n, blocked_by(body), bool(blocking_labels(labels)), _child_is_epic(title, labels))
        for (n, title, body, labels, _state) in open_issues
        if (epic in epic_parents(body) or n in index_children) and n not in done_numbers
    ]
    subdividir = [c.number for c in children if c.is_epic]  # filha-épico → subdividir, não codar
    nao_epico = [c for c in children if not c.is_epic]
    ready = ready_issues(nao_epico, unresolved)  # dep `status:done` não bloqueia (feita)
    ready_set = set(ready)
    waiting = [c.number for c in nao_epico if c.number not in ready_set]
    return EpicPlan(
        epic=epic, ready=ready, waiting=waiting, to_subdivide=subdividir, total=len(children),
    )


@dataclass(frozen=True)
class DriveResult:
    plan: EpicPlan
    dispatched: list[int] = field(default_factory=list)  # as que DISPAREI agora
    subdivided: list[int] = field(default_factory=list)  # filhas-épico que subdividi (novos filhos)
    spent_usd: float = 0.0  # gasto acumulado das filhas do épico (US$)
    budget_usd: float = 0.0  # teto configurado (0 = sem teto)
    budget_blocked: bool = False  # True = parei de despachar porque o teto estourou


# callables injetáveis (teste passa fakes; o harness liga no github/store reais)
ListFull = Callable[[str], Awaitable[list[OpenIssue]]]  # (repo) -> issues abertas (com corpo)
IsActive = Callable[[int], Awaitable[bool]]  # (número) -> já tem impl ativo?
Dispatch = Callable[[int], Awaitable[bool]]  # (número) -> enfileirou impl? True/False
SpendFor = Callable[[list[int]], Awaitable[float]]  # (números) -> gasto acumulado US$
Subdivide = Callable[[int], Awaitable[list[int]]]  # (épico-filho) -> sub-issues criadas


async def drive_epic(
    *, repo: str, epic: int, list_full: ListFull, is_active: IsActive, dispatch: Dispatch,
    wip_limit: int = 0, max_dispatch: int = 0,
    budget_usd: float = 0.0, spend_for: SpendFor | None = None,
    subdivide: Subdivide | None = None, index_children: frozenset[int] = frozenset(),
) -> DriveResult:
    """Planeja o épico e DESPACHA as filhas prontas que ainda não têm impl ativo (respeitando WIP,
    ``max_dispatch`` e o TETO DE BUDGET do épico). Não mergeia nem subdivide (guarda-corpos). O teto
    (``budget_usd``) é um freio AUTÔNOMO: o épico rodando sozinho amplifica custo — se o gasto das
    filhas já passou do teto, NÃO despacha mais (humano decide). Re-rodar pega o que destravou.
    ``index_children`` = filhas vindas do índice do breakdown (ver ``plan_epic``)."""
    plan = plan_epic(epic, await list_full(repo), index_children)
    spent = await spend_for(plan.ready + plan.waiting) if spend_for is not None else 0.0
    if budget_usd > 0 and spent >= budget_usd:
        # teto estourado: trava o despacho (o épico não queima além do limite sem humano)
        return DriveResult(
            plan=plan, dispatched=[], spent_usd=spent, budget_usd=budget_usd, budget_blocked=True,
        )
    # SUBDIVISÃO AUTOMÁTICA: filha que é ÉPICO não se implementa — quebra em sub-issues (esqueletos
    # que precisam de refino antes de codar). Agêntico (breakdown) via callable; seguro (skeletons).
    subdivididos: list[int] = []
    if subdivide is not None:
        for n in plan.to_subdivide:
            if await is_active(n):
                continue
            novos = await subdivide(n)
            if novos:
                subdivididos.append(n)
    disparados: list[int] = []
    teto = max_dispatch if max_dispatch > 0 else len(plan.ready)
    for n in plan.ready:
        if len(disparados) >= teto:
            break
        if wip_limit > 0 and len(disparados) >= wip_limit:
            break
        if await is_active(n):
            continue  # já tem impl rodando → não duplica
        if await dispatch(n):
            disparados.append(n)
    return DriveResult(
        plan=plan, dispatched=disparados, subdivided=subdivididos, spent_usd=spent,
        budget_usd=budget_usd,
    )
