"""Médico do grafo: auto-remove o `status:blocked` obsoleto (stale).

O `status:blocked` é um veredito manual/refino de "não-pronta" — mas ele NÃO se auto-limpa quando a
dependência que o motivou fecha. Resultado: uma issue cuja dep `#N` já foi mergeada continua travada
pelo label, e a cadeia do épico não anda (ex.: épico #73 — #288 presa por `status:blocked` mesmo com
a #287 já fechada). Este tick cura isso: para cada issue aberta com `status:blocked`, se ela tem
deps `#N` no corpo e TODAS já fecharam, remove o label e comenta.

Conservador de propósito: só mexe quando há deps `#N` E todas fechadas. Bloqueio sem dep `#N`
rastreável (motivo humano/outro) NÃO é tocado — o humano decide. Determinístico, testável.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Protocol

from roboto.app.deps import DEFAULT_BLOCKED_LABELS, blocked_by, blocking_labels
from roboto.orchestrator.model import Error
from roboto.result import Ok, Result


class GraphDoctorGithub(Protocol):
    async def list_open_issues_rich(
        self, repo: str, *, limit: int = ...
    ) -> Result[list[tuple[int, str, list[str]]], Error]: ...

    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str], Error]: ...

    async def get_issue_state(self, repo: str, number: int) -> Result[str, Error]: ...

    async def remove_label(self, repo: str, number: int, label: str) -> Result[None, Error]: ...

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]: ...


def is_stale_block(deps: list[int], dep_states: dict[int, str]) -> bool:
    """Bloqueio obsoleto? True só se HÁ deps `#N` e TODAS estão fechadas (então o motivo sumiu).
    Sem dep (vazio) → False (não mexe: o bloqueio é por outra razão). Pura/testável."""
    return bool(deps) and all(dep_states.get(d) == "closed" for d in deps)


async def process_graph_doctor_tick(
    github: GraphDoctorGithub,
    *,
    repos: Iterable[str],
    now: Callable[[], datetime],
    blocked_labels: frozenset[str] = DEFAULT_BLOCKED_LABELS,
) -> list[int]:
    """Varre as issues abertas com label de bloqueio; destrava as com deps `#N` todas fechadas.
    Devolve os destravados (p/ log/teste). Best-effort: erro numa issue não derruba o tick."""
    _ = now  # reservado p/ futuro (eventos datados); mantém a assinatura dos ticks
    unblocked: list[int] = []
    for repo in repos:
        listing = await github.list_open_issues_rich(repo, limit=100)
        if not isinstance(listing, Ok):
            continue
        for number, _title, labels in listing.value:
            present = blocking_labels(labels, blocked_labels)
            if not present:
                continue
            got = await github.get_issue(repo, number)
            if not isinstance(got, Ok):
                continue
            deps = blocked_by(got.value[1])  # parseia "Depende de #N" do corpo
            if not deps:
                continue  # bloqueio sem dep rastreável → não mexe (decisão humana)
            states: dict[int, str] = {}
            for dep in deps:
                st = await github.get_issue_state(repo, dep)
                states[dep] = st.value if isinstance(st, Ok) else "open"
            if not is_stale_block(deps, states):
                continue
            for label in present:
                await github.remove_label(repo, number, label)
            deps_txt = ", ".join(f"#{d}" for d in deps)
            await github.comment_pr(
                repo, number,
                f"🩺 Desbloqueio automático: as dependências ({deps_txt}) já fecharam — "
                f"removi `status:blocked`. A issue volta para a fila do fleet.",
            )
            unblocked.append(number)
    return unblocked
