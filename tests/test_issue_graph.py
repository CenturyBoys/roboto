"""Mapa de issues (árvore/DAG): função pura ``build_graph`` + endpoint ``GET /issues/tree``.

Cobre: épico→filhas ("Parte do épico #N"), depends-on ("Depende de #N"), ciclo best-effort, merge
das NOSSAS deps com as NATIVAS do GitHub, e o corte de ``xref`` entre issues desconhecidas.
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx
import pytest

from roboto.app.issue_graph import RawIssue, build_graph
from roboto.app.issue_tree_cache import tree_cache
from roboto.issues.port import Issue, IssueId, IssueLink
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result
from roboto.web.console import build_console

_TOKEN = "console-secret"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


@pytest.fixture(autouse=True)
def _reset_tree_cache() -> None:
    # o cache do tree é singleton de processo (#389); zera entre testes p/ cada um computar o SEU
    # fake (em prod o tick de fundo sobrescreve — aqui não há tick).
    tree_cache().reset()


def _edges(graph: object) -> set[tuple[int, int, str]]:
    return {(e.source, e.target, e.kind) for e in graph.edges}  # type: ignore[attr-defined]


def test_epic_child_and_depends_on_from_body() -> None:
    issues = [
        RawIssue(1, "Épico: motor vivo", "guarda-chuva", [], "open"),
        RawIssue(2, "sub A", "Pontos\n\nParte do épico #1", [], "open"),
        RawIssue(3, "sub B", "Depende de #2\n\nParte do épico #1", [], "open"),
    ]
    graph = build_graph(issues)
    assert {n.number: n.is_epic for n in graph.nodes} == {1: True, 2: False, 3: False}
    assert (1, 2, "epic-child") in _edges(graph)
    assert (1, 3, "epic-child") in _edges(graph)
    assert (3, 2, "depends-on") in _edges(graph)  # filha → bloqueadora
    assert graph.has_cycle is False


def test_folha_que_cita_epico_em_prosa_nao_e_epico() -> None:
    # bug do mapa (#526): FOLHA cujo corpo diz "Este épico (#80) implementou…" + muitos checkboxes
    # enganava o is_epic e vinha marcada como ÉPICO. No grafo, épico = título/label/pai,
    # não prosa+checkbox. #80 (título "Épico:") = épico; #526 (folha, sem "Parte do épico") = não.
    corpo_folha = "## Contexto\nEste épico (#80) implementou o ciclo.\n" + "\n".join(
        f"- [ ] passo {i}" for i in range(18)
    )
    issues = [
        RawIssue(80, "Épico: ciclo de vida do PWA", "guarda-chuva", ["epic"], "open"),
        RawIssue(526, "Testar fluxo completo", corpo_folha, ["status:to-do"], "open"),
    ]
    graph = build_graph(issues)
    byn = {n.number: n.is_epic for n in graph.nodes}
    assert byn[80] is True   # título "Épico:" + label epic
    assert byn[526] is False  # folha: cita o épico em prosa, mas não é épico


def test_depends_on_de_issue_fechada_nao_vira_bloqueio() -> None:
    # #286 fechada → não está entre as abertas; a dep da #287 já foi resolvida, então NÃO vira
    # aresta `depends-on` (nada de ⛔ no mapa por algo já pronto).
    issues = [RawIssue(287, "quórum", "Depende de #286", [], "open")]
    graph = build_graph(issues)
    assert all(e.kind != "depends-on" for e in graph.edges)


def test_merge_nossas_e_nativas_dedup() -> None:
    issues = [
        RawIssue(1, "pai", "", [], "open"),
        RawIssue(2, "filha", "Parte do épico #1", [], "open"),
    ]
    # nativa repete a hierarquia pai→filha por dois caminhos (parent e subIssues) + 1 xref conhecido
    native = [(1, 2, "subissue-native"), (1, 2, "subissue-native"), (2, 1, "xref")]
    graph = build_graph(issues, native)
    edges = _edges(graph)
    assert (1, 2, "epic-child") in edges  # a nossa
    assert (1, 2, "subissue-native") in edges  # a nativa (kind distinto convive)
    assert (2, 1, "xref") in edges
    # dedup: a aresta nativa duplicada não vira duas
    assert sum(1 for e in graph.edges if e.kind == "subissue-native") == 1


def test_xref_para_issue_desconhecida_e_cortado() -> None:
    issues = [RawIssue(2, "filha", "", [], "open")]
    # #99 não está entre os nós (PR ou issue fechada) → xref é ruído e não entra
    graph = build_graph(issues, [(99, 2, "xref"), (2, 99, "xref")])
    assert _edges(graph) == set()


def test_cycle_is_detected_without_breaking() -> None:
    issues = [
        RawIssue(1, "a", "Depende de #2", [], "open"),
        RawIssue(2, "b", "Depende de #1", [], "open"),  # ciclo 1↔2
    ]
    graph = build_graph(issues)
    assert graph.has_cycle is True
    assert len(graph.nodes) == 2  # não trava nem perde nós


# --- endpoint ----------------------------------------------------------------------------------


class _FakeIssues:
    """IssueProvider mínimo p/ o /issues/tree: corpo com nossas deps + arestas nativas injetadas.
    Canônico (Trilha P): devolve ``Issue`` e ``IssueLink`` (arestas de ``IssueId``)."""

    def __init__(
        self,
        full: list[tuple[int, str, str, list[str], str]],
        native: list[tuple[int, int, str]] | None = None,
        native_err: bool = False,
    ) -> None:
        self._full = full
        self._native = native or []
        self._native_err = native_err
        self.full_calls = 0  # quantas vezes bateu no "GitHub" (p/ provar o cache)

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        self.full_calls += 1
        return Ok(
            [
                Issue(id=IssueId.github(workspace, n), title=t, body=b, labels=lbls, state=st)
                for n, t, b, lbls, st in self._full
            ]
        )

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        if self._native_err:
            return Err(Error("github", "graphql indisponível"))
        return Ok(
            [
                (IssueId.github(workspace, s), IssueId.github(workspace, t), kind)
                for s, t, kind in self._native
            ]
        )


def _client(store: InMemoryStore, issues: object) -> httpx.AsyncClient:
    app = build_console(
        store, tenant="acme", token=_TOKEN, issues=issues, default_repo="acme/app"  # type: ignore[arg-type]
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_tree_endpoint_merges_and_requires_auth() -> None:
    store = InMemoryStore()
    src = _FakeIssues(
        full=[
            (1, "Épico X", "guarda-chuva", ["epic"], "open"),
            (2, "sub A", "Parte do épico #1", [], "open"),
            (3, "sub B", "Depende de #2\nParte do épico #1", [], "open"),
        ],
        native=[(1, 2, "subissue-native")],
    )
    async with _client(store, src) as c:
        assert (await c.get("/issues/tree")).status_code == 401  # exige token
        data = (await c.get("/issues/tree", headers=_AUTH)).json()
    assert data["repo"] == "acme/app"
    assert [n["number"] for n in data["nodes"]] == [1, 2, 3]
    assert next(n for n in data["nodes"] if n["number"] == 1)["is_epic"] is True
    edges = {(e["from"], e["to"], e["kind"]) for e in data["edges"]}
    assert (1, 2, "epic-child") in edges
    assert (3, 2, "depends-on") in edges
    assert (1, 2, "subissue-native") in edges
    assert data["has_cycle"] is False


async def test_tree_degrades_when_native_fails() -> None:
    # GraphQL nativo indisponível → o mapa ainda sai com as NOSSAS deps (fonte primária).
    store = InMemoryStore()
    src = _FakeIssues(
        full=[(2, "sub A", "Parte do épico #1", [], "open")], native_err=True
    )
    async with _client(store, src) as c:
        data = (await c.get("/issues/tree", headers=_AUTH)).json()
    assert [n["number"] for n in data["nodes"]] == [2]
    assert {(e["from"], e["to"], e["kind"]) for e in data["edges"]} == {(1, 2, "epic-child")}


async def test_tree_esconde_issue_finalizada_status_done() -> None:
    # #455: issue com `status:done` SAI do mapa (finalizada = finalizada), mesmo que o GitHub a
    # mantenha OPEN — caso do Dependency Dashboard (bot Renovate nunca fecha). Fica só a aberta.
    store = InMemoryStore()
    src = _FakeIssues(
        full=[
            (1, "Épico X", "guarda-chuva", ["epic"], "open"),
            (97, "Dependency Dashboard", "painel do renovate", ["status:done"], "open"),
        ]
    )
    async with _client(store, src) as c:
        data = (await c.get("/issues/tree", headers=_AUTH)).json()
    assert [n["number"] for n in data["nodes"]] == [1]  # a #97 (status:done) não aparece


async def test_tree_boot_computa_sob_demanda_e_cacheia() -> None:
    # cache vazio (boot): o endpoint computa UMA vez (bate no "GitHub") e popula o snapshot.
    store = InMemoryStore()
    src = _FakeIssues(full=[(1, "Épico X", "guarda-chuva", ["epic"], "open")])
    async with _client(store, src) as c:
        data = (await c.get("/issues/tree", headers=_AUTH)).json()
    assert [n["number"] for n in data["nodes"]] == [1]
    assert src.full_calls == 1  # computou sob demanda
    assert tree_cache().get("acme/app") is not None  # populou o snapshot


async def test_tree_serve_snapshot_sem_rebater_no_github() -> None:
    # #389: com o snapshot já no cache (o tick preencheria), o endpoint SERVE sem rebater no GitHub.
    store = InMemoryStore()
    src = _FakeIssues(full=[(1, "Épico X", "x", ["epic"], "open")])
    async with _client(store, src) as c:
        await c.get("/issues/tree", headers=_AUTH)  # 1ª: computa + cacheia (full_calls=1)
        await c.get("/issues/tree", headers=_AUTH)  # 2ª: lê o snapshot
        await c.get("/issues/tree", headers=_AUTH)  # 3ª: idem
    assert src.full_calls == 1  # só a 1ª bateu no GitHub; as outras vieram do snapshot


async def test_tree_payload_puro_sem_http() -> None:
    # compute_tree_payload: função compartilhada pelo tick e pelo handler (mesma lógica).
    from roboto.app.issue_tree_cache import compute_tree_payload

    src = _FakeIssues(
        full=[(1, "E", "x", ["epic"], "open"), (2, "s", "Parte do épico #1", [], "open")]
    )
    payload = await compute_tree_payload(src, "acme/app", limit=100)  # type: ignore[arg-type]
    nodes = payload["nodes"]
    edges = payload["edges"]
    assert [n["number"] for n in nodes] == [1, 2]  # type: ignore[attr-defined,index]
    assert {(e["from"], e["to"], e["kind"]) for e in edges} == {(1, 2, "epic-child")}  # type: ignore[attr-defined,index]
