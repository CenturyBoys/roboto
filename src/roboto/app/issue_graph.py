"""Grafo de issues (árvore/DAG) para o cockpit: cruza as NOSSAS dependências (gravadas no corpo da
issue pelo breakdown/refino) com as NATIVAS do GitHub (sub-issues, tracked, cross-refs).

Função PURA e testável: recebe as issues abertas (com corpo) + as arestas nativas já resolvidas e
devolve ``nodes``/``edges`` — SEM I/O. Quem busca no GitHub (REST + GraphQL) é o cliente/console;
aqui só se cruza e deduplica. As NOSSAS deps são a fonte PRIMÁRIA; as nativas enriquecem.

Arestas (``kind``), sempre no sentido "pai/bloqueador → dependente" (facilita montar a árvore):
- ``epic-child``       — "Parte do épico #N" no corpo da filha (N é o épico). NOSSA.
- ``depends-on``       — "Depende de #N" / "blocked by #N" no corpo (reusa ``app/deps.blocked_by``);
                         sentido = filha → bloqueadora (quem depende aponta para quem bloqueia).
- ``subissue-native``  — sub-issue / trackedIssues nativos do GitHub (pai → filha). NATIVA.
- ``xref``             — "mentioned in #N" (cross-reference do timeline). NATIVA, só ENTRE issues
                         conhecidas (enriquecimento ruidoso: PRs/issues fechadas ficam de fora).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from roboto.app.deps import blocked_by

# "Parte do épico #N" (como o breakdown_apply grava nas sub-issues) → N é o épico desta filha.
_EPIC_PARENT = re.compile(r"parte do [eé]pico\s*#(\d+)", re.IGNORECASE)
# "épico"/"epic" como PALAVRA no TÍTULO (sinal forte e barato). NÃO olhamos o corpo: uma FOLHA que
# menciona "este épico #N" em prosa + tem muitos checkboxes enganava o is_epic do breakdown e vinha
# marcada como épico no mapa (bug: #526 era folha e aparecia como épico). No grafo, épico = tem o
# label `epic`, ou "épico" no título, ou é PAI de alguma filha (ver _epic_node).
_EPIC_TITLE = re.compile(r"\b[eé]pico\b|\bepic\b", re.IGNORECASE)


def _epic_node(title: str, labels: Sequence[str], is_parent: bool) -> bool:
    """Um nó é ÉPICO no grafo se: é PAI de alguma filha (alguém o aponta como épico/sub-issue), OU
    tem o label `epic`, OU "épico"/"epic" no TÍTULO. Não usa prosa+checkbox do corpo (falso-positivo
    em folhas que citam o épico pai)."""
    if is_parent:
        return True
    if any((lab or "").strip().lower() == "epic" for lab in labels):
        return True
    return bool(_EPIC_TITLE.search(title or ""))


def is_done_issue(labels: Sequence[str]) -> bool:
    """A issue está FINALIZADA pela frota (label `status:done`)? O mapa esconde essas — issue
    finalizada SAI do mapa, igual a uma fechada. Cobre o caso do Dependency Dashboard (o bot do
    Renovate mantém a issue OPEN pra sempre) e qualquer issue que a frota concluiu mas o GitHub não
    auto-fechou. (#455)"""
    return any((lab or "").strip().lower() == "status:done" for lab in labels)


@dataclass(frozen=True)
class RawIssue:
    """Issue aberta crua, como vem do GitHub (precisa do CORPO p/ parsear as nossas deps)."""

    number: int
    title: str
    body: str
    labels: list[str]
    state: str | None = None


@dataclass(frozen=True)
class IssueNode:
    number: int
    title: str
    labels: list[str]
    is_epic: bool
    state: str | None


@dataclass(frozen=True)
class IssueEdge:
    source: int  # pai/bloqueador
    target: int  # filha/dependente
    kind: str  # epic-child | depends-on | subissue-native | xref


@dataclass(frozen=True)
class IssueGraph:
    nodes: list[IssueNode]
    edges: list[IssueEdge]
    has_cycle: bool  # ciclo detectado (best-effort) — a UI deve desenhar sem travar


def epic_parents(body: str) -> list[int]:
    """Números dos épicos a que este corpo diz pertencer ("Parte do épico #N"), sem repetição."""
    nums: list[int] = []
    for n in _EPIC_PARENT.findall(body or ""):
        if int(n) not in nums:
            nums.append(int(n))
    return nums


def build_graph(
    issues: Sequence[RawIssue], native_edges: Iterable[tuple[int, int, str]] = ()
) -> IssueGraph:
    """Cruza as NOSSAS deps (do corpo) com as NATIVAS (já resolvidas) e devolve o grafo deduplicado.

    Dedup por ``(source, target, kind)``: a mesma aresta nativa vinda de dois lados (``parent`` e
    ``subIssues``) colapsa; arestas de KINDS diferentes convivem (épico-nosso × sub-issue-nativa).
    ``xref`` só entra se ambas as pontas forem issues conhecidas (corta o ruído de PRs/fechadas).
    """
    native_edges = list(native_edges)  # materializa: iteramos 2x (parents+loop); gerador esgotaria
    # PAIS: quem é apontado como épico/pai de sub-issue (nossa "Parte do épico #N" + nativas). Usado
    # p/ marcar o nó como épico SEM a heurística de corpo (que dava falso-positivo em folha).
    parents: set[int] = {e for i in issues for e in epic_parents(i.body)}
    parents |= {s for s, _t, k in native_edges if k in ("epic-child", "subissue-native")}
    nodes = [
        IssueNode(
            i.number, i.title, list(i.labels),
            _epic_node(i.title, i.labels, i.number in parents), i.state,
        )
        for i in issues
    ]
    known = {n.number for n in nodes}

    edges: list[IssueEdge] = []
    seen: set[tuple[int, int, str]] = set()

    def add(source: int, target: int, kind: str) -> None:
        if source == target:  # auto-laço não é dependência real
            return
        key = (source, target, kind)
        if key in seen:
            return
        seen.add(key)
        edges.append(IssueEdge(source=source, target=target, kind=kind))

    for i in issues:
        for epic in epic_parents(i.body):  # "Parte do épico #N": N (pai) → esta (filha)
            add(epic, i.number, "epic-child")  # épico pode estar off-page: a aresta ainda informa
        for blocker in blocked_by(i.body):  # "Depende de #N": esta (filha) → N (bloqueadora)
            # só é bloqueio se a dep está ABERTA (está em `known` = issues abertas). Dep FECHADA já
            # foi resolvida → não vira aresta/⛔ (o #286 fechado seguia travando a #287 no mapa).
            if blocker in known:
                add(i.number, blocker, "depends-on")

    for source, target, kind in native_edges:
        if kind == "xref" and (source not in known or target not in known):
            continue
        add(source, target, kind)

    return IssueGraph(nodes=nodes, edges=edges, has_cycle=_has_cycle(edges))


def _has_cycle(edges: Sequence[IssueEdge]) -> bool:
    """DFS com 3 cores sobre o grafo dirigido inteiro: há aresta de retorno (ciclo)? Best-effort —
    um épico que (por engano) depende de uma filha, ou refs circulares, não podem travar a UI."""
    adjacency: dict[int, list[int]] = {}
    for e in edges:
        adjacency.setdefault(e.source, []).append(e.target)

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = {}

    def visit(node: int) -> bool:
        color[node] = GRAY
        for nxt in adjacency.get(node, ()):
            c = color.get(nxt, WHITE)
            if c == GRAY:
                return True
            if c == WHITE and visit(nxt):
                return True
        color[node] = BLACK
        return False

    return any(color.get(node, WHITE) == WHITE and visit(node) for node in list(adjacency))


def find_cycle(adjacency: dict[int, list[int]]) -> list[int]:
    """Localiza UM ciclo no grafo dirigido e devolve seus nós na ordem (fechando no 1º), ou []
    se não há ciclo. DFS com 3 cores + pilha: ao achar uma aresta de retorno (nó GRAY na pilha),
    recorta a pilha do nó repetido até o topo. Pura/testável — o graph-doctor usa pra NOMEAR o ciclo
    (e escalar), não só saber que existe. (#478)"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = {}
    stack: list[int] = []
    found: list[int] = []

    def visit(node: int) -> bool:
        color[node] = GRAY
        stack.append(node)
        for nxt in adjacency.get(node, ()):
            c = color.get(nxt, WHITE)
            if c == GRAY:  # aresta de retorno → ciclo: recorta a pilha do nó repetido
                i = stack.index(nxt)
                found.extend([*stack[i:], nxt])
                return True
            if c == WHITE and visit(nxt):
                return True
        color[node] = BLACK
        stack.pop()
        return False

    for n in list(adjacency):
        if color.get(n, WHITE) == WHITE and visit(n):
            return found
    return []
