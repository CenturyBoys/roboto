"""Snapshot em memória do mapa de issues (#389): o `/issues/tree` batia no GitHub AO VIVO a cada
chamada (REST + GraphQL), sem cache. Com a Frota agora no rail (sempre montada, poll de 4s) + o
Mapa, isso martelava o GitHub e deixava a UI lenta.

Modelo (decisão do dono): um TICK DE FUNDO recomputa o tree a cada ~30s e guarda aqui; o endpoint
só LÊ o snapshot (instantâneo). O usuário nunca espera o round-trip do GitHub. No boot (cache vazio)
o handler computa UMA vez sob demanda e popula. A parte CARA (grafo derivado do GitHub) é cacheada;
o bloco `driver` (runs ativos, do banco) é montado fresco no handler, pois muda rápido.
"""

from __future__ import annotations

from roboto.app.issue_graph import IssueGraph, RawIssue, build_graph, is_done_issue
from roboto.issues.port import IssueProvider
from roboto.result import Err, Ok


def graph_payload(repo: str, graph: IssueGraph) -> dict[str, object]:
    """Shape do mapa (nodes + edges). `from` é palavra-chave em py → vai como string na aresta."""
    return {
        "repo": repo,
        "nodes": [
            {
                "number": n.number,
                "title": n.title,
                "labels": n.labels,
                "is_epic": n.is_epic,
                "state": n.state,
            }
            for n in graph.nodes
        ],
        "edges": [{"from": e.source, "to": e.target, "kind": e.kind} for e in graph.edges],
        "has_cycle": graph.has_cycle,
    }


async def compute_tree_payload(
    issues: IssueProvider, repo: str, *, limit: int = 100
) -> dict[str, object]:
    """Monta o payload do grafo cruzando NOSSAS deps (corpo) + NATIVAS do GitHub (GraphQL). É a
    parte CARA (bate no GitHub). Usada pelo tick (fundo) e pelo handler (fallback de boot) — mesma
    lógica, sem duplicar. Err do GitHub degrada gracioso (payload com `error`/sem nativas)."""
    full = await issues.list_open_issues_full(repo, limit=limit)
    if isinstance(full, Err):
        return {
            "repo": repo, "nodes": [], "edges": [], "has_cycle": False,
            "error": full.error.message,
        }
    # issue FINALIZADA sai do mapa (pedido do dono): o GitHub só devolve abertas, mas a frota marca
    # `status:done` ANTES de o GitHub fechar — e algumas NUNCA fecham (Dependency Dashboard do bot
    # Renovate fica OPEN pra sempre). Filtra aqui p/ o mapa mostrar só o que está EM ABERTO. (#455)
    vivas = [issue for issue in full.value if not is_done_issue(issue.labels)]
    raws = [
        RawIssue(
            number=issue.id.number, title=issue.title, body=issue.body,
            labels=issue.labels, state=issue.state,
        )
        for issue in vivas
    ]
    native = await issues.native_issue_links(repo, [issue.id for issue in vivas])
    native_edges = (
        [(s.number, t.number, kind) for s, t, kind in native.value]
        if isinstance(native, Ok)
        else []  # Err → só as nossas
    )
    return graph_payload(repo, build_graph(raws, native_edges))


class TreeCache:
    """Cache em memória do payload do grafo, POR REPO. O tick sobrescreve a cada ciclo (não precisa
    de TTL — fica sempre fresco). O handler lê; se vazio (boot), computa e seta."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, object]] = {}

    def get(self, repo: str) -> dict[str, object] | None:
        return self._data.get(repo)

    def set(self, repo: str, payload: dict[str, object]) -> None:
        self._data[repo] = payload

    def reset(self) -> None:
        """Esvazia o cache (isolamento de teste; em prod o tick só sobrescreve)."""
        self._data.clear()


# singleton do processo: o console (handler) e o runtime (tick) compartilham a MESMA instância.
_CACHE = TreeCache()


def tree_cache() -> TreeCache:
    return _CACHE
