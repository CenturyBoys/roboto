"""Médico do grafo: cura automática do grafo de issues pra ele não ficar quebrado em silêncio.

Três curas determinísticas, todas best-effort (erro numa issue não derruba o tick), rodando ANTES do
driver (próximo tick já vê a issue destravada):

1. **Stale `status:blocked`** — o label é um veredito manual/refino de "não-pronta", mas NÃO se
   auto-limpa quando a dependência que o motivou fecha. Para cada issue aberta com `status:blocked`,
   se ela tem deps `#N` E TODAS já fecharam, remove o label e comenta.

2. **Órfão de épico fechado** — uma filha cujos épicos-pai ("Parte do épico #N") estão TODOS
   fechados nunca é enumerada por nenhum driver vivo (o driver só anda os filhos de épico ABERTO) →
   fica parada pra sempre, sumida do mapa, travando seus dependentes. A cura re-ancora a órfã (e as
   irmãs que compartilham o pai morto) no épico VIVO que já a referencia — grava "Parte do épico #N"
   no corpo (fonte de verdade que o driver lê) e comenta. Sem épico vivo candidato → sinaliza
   `needs-human:orphan` + comenta (fica VISÍVEL pro humano decidir).

3. **`status:failed` espúrio** — `status:failed` NÃO bloqueia o gate (por design), mas um label
   herdado/colado por engano numa issue que NUNCA rodou (sem run FAILED no store) deixa a issue
   vermelha e confunde. A cura remove o label quando não há run de falha REAL — preserva a falha
   legítima (com run).

Conservador de propósito (det→agente→humano): só mexe quando o sinal é inequívoco. Puro onde dá
(funções testáveis); I/O fino no tick.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Protocol

from roboto.app.deps import DEFAULT_BLOCKED_LABELS, blocked_by, blocking_labels
from roboto.app.issue_graph import epic_parents, find_cycle, is_done_issue
from roboto.issues.port import Issue, IssueId
from roboto.orchestrator.model import Error, RunState
from roboto.orchestrator.store import Store
from roboto.result import Ok, Result

ORPHAN_LABEL = "needs-human:orphan"
CYCLE_LABEL = "needs-human:cycle"
# "épico"/"epic" como PALAVRA no título — sinal estrutural barato de que a issue é um épico.
_EPIC_TITLE = re.compile(r"\b[eé]pico\b|\bepic\b", re.IGNORECASE)


class GraphDoctorGithub(Protocol):
    # porta de issue (Trilha P): o médico do grafo lê as abertas (com corpo, p/ as deps `#N` e os
    # marcadores de épico), checa o estado de deps/pais e cura — tudo por id canônico.
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]: ...

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]: ...

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]: ...

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]: ...

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]: ...

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]: ...


def is_stale_block(deps: list[int], dep_states: dict[int, str]) -> bool:
    """Bloqueio obsoleto? True só se HÁ deps `#N` e TODAS estão fechadas (então o motivo sumiu).
    Sem dep (vazio) → False (não mexe: o bloqueio é por outra razão). Pura/testável."""
    return bool(deps) and all(dep_states.get(d) == "closed" for d in deps)


def is_epic_issue(title: str, labels: list[str]) -> bool:
    """A issue é um ÉPICO? Sinal estrutural e barato: label `epic`, ou "épico"/"epic" no TÍTULO.
    Determinismo primeiro — não lê prosa do corpo (falso-positivo em folha que cita o pai)."""
    if any((lab or "").strip().lower() == "epic" for lab in labels):
        return True
    return bool(_EPIC_TITLE.search(title or ""))


def is_orphan(parents: list[int], parent_states: dict[int, str]) -> bool:
    """A issue é ÓRFÃ de épico? True só se ela declara épico-pai (`Parte do épico #N`) e TODOS os
    pais declarados estão FECHADOS — nenhum driver vivo a enumera. Sem pai declarado → False (não é
    filha de épico; não é problema do grafo de épico). Pura/testável."""
    return bool(parents) and all(parent_states.get(p) == "closed" for p in parents)


def _references(body: str, num: int) -> bool:
    """O corpo cita `#num` como token (não seguido de outro dígito — `#51` não casa `#513`)."""
    return re.search(rf"#{num}(?!\d)", body or "") is not None


def pick_live_epic(targets: list[int], open_epics: list[tuple[int, str]]) -> int | None:
    """Épico VIVO (aberto) onde re-ancorar o órfão: o de menor número cujo corpo referencia QUALQUER
    um dos ``targets`` (o próprio órfão + irmãs que compartilham o pai morto). None = nenhum
    candidato (→ escala p/ humano). Determinística (ordena por número). Pura/testável."""
    for epic_num, body in sorted(open_epics):
        if any(_references(body, t) for t in targets):
            return epic_num
    return None


def wire_epic(body: str, epic: int) -> str:
    """Grava no corpo da órfã a aresta LEGÍVEL (`Parte do épico #N`) — a fonte de verdade que o
    driver/epic-closing/mapa leem. Idempotente: não repete o que ``epic_parents`` já vê. Linha NOVA
    (não mexe na prosa existente, frágil)."""
    if epic in epic_parents(body or ""):
        return body or ""
    linha = (
        f"> **Parte do épico #{epic}** "
        "_(re-ancoragem pelo graph-doctor — pai anterior fechado)_"
    )
    return (body or "").rstrip() + "\n\n" + linha + "\n"


def is_spurious_failed(labels: list[str], has_failed_run: bool) -> bool:
    """`status:failed` ESPÚRIO? True se a issue tem o label mas NÃO há run FAILED real (label
    herdado/colado por engano). Falha legítima (com run) → preserva. Pura/testável."""
    has_label = any((lab or "").strip().lower() == "status:failed" for lab in labels)
    return has_label and not has_failed_run


async def _parent_states(
    provider: GraphDoctorGithub, repo: str, parents: Iterable[int], open_states: dict[int, str]
) -> dict[int, str]:
    """Estado (`open`/`closed`) de cada épico-pai: usa o que já veio nas abertas; o resto (ausente =
    provável fechada) confirma via ``get_issue_state``."""
    states: dict[int, str] = {}
    for p in parents:
        if p in open_states:
            states[p] = open_states[p]
            continue
        st = await provider.get_issue_state(IssueId.github(repo, p))
        states[p] = st.value if isinstance(st, Ok) else "closed"
    return states


async def _heal_orphans(provider: GraphDoctorGithub, repo: str, issues: list[Issue]) -> list[int]:
    """Re-ancora órfãos (pais todos fechados) no épico vivo que os referencia; sem candidato →
    `needs-human:orphan`. Devolve os curados (re-ancorados ou sinalizados)."""
    open_states = {i.id.number: i.state for i in issues}
    open_epics = [(i.id.number, i.body) for i in issues if is_epic_issue(i.title, i.labels)]
    # candidatos a órfão: aberta, não-done, não-épico, com épico-pai declarado.
    cand = [
        i for i in issues
        if not is_done_issue(i.labels)
        and not is_epic_issue(i.title, i.labels)
        and epic_parents(i.body)
    ]
    # mapa órfão → pais (fechados); e irmãs por pai morto compartilhado.
    orphans: dict[int, list[int]] = {}
    for i in cand:
        parents = epic_parents(i.body)
        states = await _parent_states(provider, repo, parents, open_states)
        if is_orphan(parents, states):
            orphans[i.id.number] = parents
    by_num = {i.id.number: i for i in cand}
    healed: list[int] = []
    for num, parents in orphans.items():
        siblings = [o for o, ps in orphans.items() if o != num and set(ps) & set(parents)]
        target = pick_live_epic([num, *siblings], open_epics)
        issue = by_num[num]
        if target is None:  # nenhum épico vivo → fica VISÍVEL pro humano
            await provider.add_label(issue.id, ORPHAN_LABEL)
            await provider.comment(
                issue.id,
                f"🩺 Órfão do grafo: os épicos-pai ({', '.join(f'#{p}' for p in parents)}) estão "
                "fechados e nenhum épico aberto te referencia. Marquei `needs-human:orphan` — "
                "re-ancore num épico vivo (ou feche) pra destravar a cadeia.",
            )
            healed.append(num)
            continue
        novo = wire_epic(issue.body, target)
        if novo == issue.body:
            continue  # já estava ancorada nele (idempotente)
        res = await provider.update_issue(issue.id, title=issue.title, body=novo)
        if not isinstance(res, Ok):
            continue
        await provider.comment(
            issue.id,
            f"🩺 Re-ancoragem automática: os épicos-pai ({', '.join(f'#{p}' for p in parents)}) "
            f"fecharam — re-ancorei em #{target} (épico vivo que te referencia). Volta pro driver.",
        )
        healed.append(num)
    return healed


async def _heal_spurious_failed(
    provider: GraphDoctorGithub, store: Store, tenant: str, issues: list[Issue]
) -> list[int]:
    """Remove `status:failed` espúrio (sem run FAILED real) das abertas. Devolve os limpos."""
    failed_targets: set[tuple[str, str]] = {
        (r.repo, r.issue_id)
        for r in await store.list_runs(tenant, 500)
        if r.state is RunState.FAILED
    }
    cleaned: list[int] = []
    for i in issues:
        has_run = (i.id.workspace, str(i.id.number)) in failed_targets
        if not is_spurious_failed(i.labels, has_run):
            continue
        await provider.remove_label(i.id, "status:failed")
        await provider.comment(
            i.id,
            "🩺 Removi `status:failed`: não há execução de falha real para esta issue (label "
            "herdado/colado por engano). Ela volta para a fila do fleet.",
        )
        cleaned.append(i.id.number)
    return cleaned


def _dep_adjacency(issues: list[Issue]) -> dict[int, list[int]]:
    """Grafo de BLOQUEIO (`Depende de #N`) entre as issues ABERTAS: só arestas cujo alvo também está
    aberto (dep fechada já foi resolvida, não forma ciclo vivo). Pura. (#478)"""
    open_nums = {i.id.number for i in issues}
    adj: dict[int, list[int]] = {}
    for i in issues:
        for dep in blocked_by(i.body):
            if dep in open_nums:
                adj.setdefault(i.id.number, []).append(dep)
    return adj


async def _heal_cycles(provider: GraphDoctorGithub, repo: str, issues: list[Issue]) -> list[int]:
    """Detecta CICLO de dependências (`A→B→A`) entre issues abertas e ESCALA (não remove aresta
    sozinho — é destrutivo): marca cada issue do ciclo com `needs-human:cycle` + comenta UMA vez
    (dedup pelo label) nomeando o ciclo. O ciclo trava a ordenação do driver (ninguém fica pronto),
    então precisa de um humano quebrar a aresta errada. Conservador. (#478)"""
    cycle = find_cycle(_dep_adjacency(issues))
    if not cycle:
        return []
    by_num = {i.id.number: i for i in issues}
    nodes = [n for n in dict.fromkeys(cycle) if n in by_num]  # dedup, só os conhecidos
    caminho = " → ".join(f"#{n}" for n in [*cycle])
    escalados: list[int] = []
    for num in nodes:
        issue = by_num[num]
        if any((lab or "").strip().lower() == CYCLE_LABEL for lab in issue.labels):
            continue  # já escalado neste episódio (dedup)
        await provider.add_label(issue.id, CYCLE_LABEL)
        await provider.comment(
            issue.id,
            f"🩺 CICLO de dependências detectado: {caminho}. Isso trava a ordenação do driver "
            "(nenhuma issue fica pronta). Marquei `needs-human:cycle` — quebre a aresta errada "
            "(remova um `Depende de #N`) para destravar a cadeia.",
        )
        escalados.append(num)
    return escalados


async def process_graph_doctor_tick(
    provider: GraphDoctorGithub,
    *,
    repos: Iterable[str],
    now: Callable[[], datetime],
    blocked_labels: frozenset[str] = DEFAULT_BLOCKED_LABELS,
    store: Store | None = None,
    tenant: str = "",
) -> list[int]:
    """Varre as issues abertas e cura o grafo: (1) destrava `status:blocked` com deps `#N` fechadas,
    (2) re-ancora órfãos de épico fechado, (3) limpa `status:failed` espúrio (precisa de ``store``).
    Devolve os números tocados (p/ log/teste). Best-effort: erro numa issue não derruba o tick."""
    _ = now  # reservado p/ futuro (eventos datados); mantém a assinatura dos ticks
    touched: list[int] = []
    for repo in repos:
        listing = await provider.list_open_issues_full(repo, limit=100)
        if not isinstance(listing, Ok):
            continue
        issues = listing.value
        # (1) stale status:blocked
        for issue in issues:
            present = blocking_labels(issue.labels, blocked_labels)
            if not present:
                continue
            deps = blocked_by(issue.body)  # parseia "Depende de #N" do corpo
            if not deps:
                continue  # bloqueio sem dep rastreável → não mexe (decisão humana)
            states: dict[int, str] = {}
            for dep in deps:
                st = await provider.get_issue_state(IssueId.github(repo, dep))
                states[dep] = st.value if isinstance(st, Ok) else "open"
            if not is_stale_block(deps, states):
                continue
            for label in present:
                await provider.remove_label(issue.id, label)
            deps_txt = ", ".join(f"#{d}" for d in deps)
            await provider.comment(
                issue.id,
                f"🩺 Desbloqueio automático: as dependências ({deps_txt}) já fecharam — "
                f"removi `status:blocked`. A issue volta para a fila do fleet.",
            )
            touched.append(issue.id.number)
        # (2) órfãos de épico fechado
        touched.extend(await _heal_orphans(provider, repo, issues))
        # (3) status:failed espúrio (só com store p/ consultar runs reais)
        if store is not None:
            touched.extend(await _heal_spurious_failed(provider, store, tenant, issues))
        # (4) ciclo de dependências → escala (não remove aresta sozinho) (#478)
        touched.extend(await _heal_cycles(provider, repo, issues))
    return touched
