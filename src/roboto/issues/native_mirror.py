"""Espelho em markdown das issues nativas no repo (Trilha P, P2 #448; §6, §8.3).

O Postgres é a verdade; este espelho é um write-through DURÁVEL e AUDITÁVEL: cada issue vira um
arquivo ``.roboto/issues/NNNN.md`` dentro do repo-alvo, com front-matter YAML-ish (status, labels,
deps, épico) + o corpo em markdown. É **best-effort** (§8.3): se a escrita do espelho falhar, o
chamador loga e segue — a operação no pg JÁ retornou ``Ok``, e a verdade não pode ser barrada pelo
espelho. Serve ao "a issue vive no repo" sem acoplar o fluxo a I/O de disco/git.

``render_issue_md`` é uma função PURA (testável sem I/O). ``IssueMirror`` é a porta de escrita;
``FsIssueMirror`` grava no filesystem sob a convenção de workdir do fleet (``/work/<repo>`` — ver
``runtime.py``), em ``<root>/<repo>/.roboto/issues/NNNN.md``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from roboto.issues.port import Issue, IssueLink
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result


def _front_matter_list(values: list[str]) -> str:
    """Lista YAML-ish inline: ``[a, b, c]`` (vazia = ``[]``). Determinístico."""
    return "[" + ", ".join(values) + "]"


def render_issue_md(
    issue: Issue,
    labels: list[str],
    edges: list[IssueLink],
    comments: list[str],
) -> str:
    """Renderiza o markdown do espelho de UMA issue. Função PURA (sem I/O) — unit-testável.

    Front-matter YAML-ish: ``status``, ``labels``, ``deps`` (alvos de arestas ``depends_on``)
    e ``epic`` (1º alvo de aresta ``epic``/``child_of``); depois o título (H1) e o corpo.
    ``edges`` são arestas canônicas ``(source, target, kind)`` a partir desta issue."""
    deps = [target.short_label() for _src, target, kind in edges if kind == "depends_on"]
    epic = next(
        (target.short_label() for _src, target, kind in edges if kind in ("epic", "child_of")),
        "",
    )
    lines = [
        "---",
        f"status: {issue.status.value if issue.status is not None else ''}",
        f"state: {issue.state}",
        f"labels: {_front_matter_list(labels)}",
        f"deps: {_front_matter_list(deps)}",
        f"epic: {epic}",
        "---",
        "",
        f"# {issue.title}",
        "",
        issue.body,
    ]
    if comments:
        lines += ["", "## Comentários", ""]
        lines += [f"- {c}" for c in comments]
    return "\n".join(lines) + "\n"


class IssueMirror(Protocol):
    """Porta de escrita do espelho. Best-effort: devolve ``Result``, mas o chamador IGNORA o erro
    (§8.3) — a verdade é o pg."""

    async def write(self, repo: str, number: int, markdown: str) -> Result[None, Error]: ...


class FsIssueMirror:
    """Espelho em filesystem: grava ``<root>/<repo>/.roboto/issues/NNNN.md`` (``root`` default
    ``/work``, a convenção de workdir do fleet — ver ``runtime.py``).

    TODO(#448, follow-up): o COMMIT git do espelho é fatia seguinte — deve virar um efeito no outbox
    (write-through transacional, exactly-once, como os demais efeitos). Por ora a escrita em disco
    já satisfaz "a issue vive no repo"; o versionamento/push fica para a fatia do outbox."""

    def __init__(self, root: str = "/work") -> None:
        self._root = Path(root)

    def _path(self, repo: str, number: int) -> Path:
        return self._root / repo / ".roboto" / "issues" / f"{number:04d}.md"

    async def write(self, repo: str, number: int, markdown: str) -> Result[None, Error]:
        try:
            path = self._path(repo, number)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(markdown, encoding="utf-8")
        except OSError as exc:  # best-effort: nunca propaga — a verdade é o pg (§8.3)
            return Err(Error(kind="effect", message=f"espelho falhou: {exc}"))
        return Ok(None)
