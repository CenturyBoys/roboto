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

import logging
from pathlib import Path
from typing import Protocol

from roboto.app.git_ops import GitError, SubprocessGit
from roboto.issues.port import Issue, IssueLink
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

_log = logging.getLogger(__name__)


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

    O versionamento git do espelho é feito por ``GitIssueMirror`` (abaixo), que DECORA este
    ``FsIssueMirror``: grava em disco e commita o arquivo. ``FsIssueMirror`` segue puro-disco."""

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


class MirrorGit(Protocol):
    """Operações git mínimas p/ versionar o espelho de UMA issue nativa. Estrutural: o
    ``SubprocessGit`` do fleet a satisfaz (via ``SubprocessMirrorGit``); o teste injeta um fake.

    ``commit_paths`` deve fazer ``git add <paths>`` + ``git commit`` ESCOPADO a ``repo_root`` e
    SOMENTE aos ``paths`` dados — nunca um ``git add -A`` que varreria a árvore de trabalho suja do
    fleet (``/work`` é compartilhado entre runs). ``push`` é um passo SEPARADO e OPCIONAL (ver
    ``GitIssueMirror``). Ambos devolvem ``Result`` (não levantam no fluxo esperado)."""

    async def commit_paths(
        self, repo_root: str, paths: list[str], message: str
    ) -> Result[None, Error]: ...

    async def push(self, repo_root: str) -> Result[None, Error]: ...


class SubprocessMirrorGit:
    """Adapter de ``MirrorGit`` por subprocess (IO real; não exercitado no tier-1). Reusa o
    ``SubprocessGit`` do fleet — mesma disciplina de timeout/``GitError`` e mesma identidade
    (``fleet@roboto.dev``). Cada chamada roda ``git`` com ``cwd = repo_root`` (o checkout do repo).

    O commit é ESCOPADO: ``git add <paths>`` adiciona SÓ o(s) arquivo(s) do espelho (nunca
    ``add -A``), e o commit só acontece se há algo staged — assim um espelho idempotente (md igual)
    não gera commit vazio e a árvore suja do run não é varrida. A mensagem já vem LIMPA do
    ``GitIssueMirror`` (sem co-autor/rodapé); o commit usa a identidade do fleet, sem trailer."""

    def __init__(self) -> None:
        # nada a guardar: cada op recebe o repo_root e cria um SubprocessGit por-cwd.
        pass

    async def commit_paths(
        self, repo_root: str, paths: list[str], message: str
    ) -> Result[None, Error]:
        git = SubprocessGit(repo_root)
        try:
            # add ESCOPADO aos paths do espelho — JAMAIS `add -A` (não varrer a árvore suja).
            await git._git_checked("add", "--", *paths)
            # só commita se há algo staged; md idêntico = nada staged = no-op (sem commit vazio).
            if await git._git("diff", "--cached", "--quiet") == 0:
                return Ok(None)
            await git._git_checked(
                "-c", "user.email=fleet@roboto.dev", "-c", "user.name=roboto",
                "commit", "-m", message, "--", *paths,
            )
        except GitError as exc:
            return Err(Error(kind="effect", message=f"commit do espelho falhou: {exc}"))
        return Ok(None)

    async def push(self, repo_root: str) -> Result[None, Error]:
        git = SubprocessGit(repo_root)
        try:
            # push da branch ATUAL do checkout (sem --force: o espelho não deve sobrescrever nada).
            await git._git_checked("push", "origin", "HEAD")
        except GitError as exc:
            return Err(Error(kind="effect", message=f"push do espelho falhou: {exc}"))
        return Ok(None)


class GitIssueMirror:
    """Espelho versionado em git: DECORA um ``FsIssueMirror`` (grava em disco) e depois COMMITA o
    arquivo do espelho no próprio repo, dando-lhe história git (auditável/reconstruível).

    Best-effort (§8.3): se a escrita em disco falhar, devolve esse ``Err`` (não há o que commitar);
    se SÓ o git falhar, o ``Err``/``GitError`` é ENGOLIDO (logado) e ``write`` ainda devolve
    ``Ok(None)`` — a verdade é o pg e o espelho JAMAIS pode barrar o chamador. O
    ``NativeIssueProvider`` já descarta o resultado do espelho de propósito; manter
    ``GitIssueMirror`` auto-consistentemente best-effort é defensivo.

    Por que NÃO o outbox run-scoped (decisão): o outbox (``enqueue_effect`` em
    ``orchestrator/core.py``) exige um ``Run`` para dar exactly-once, mas as mutações do
    ``NativeIssueProvider`` são chamadas síncronas de provider SEM contexto de ``run``. Além disso o
    espelho é uma PROJEÇÃO reconstruível (pg → md), então exactly-once não é load-bearing para ele:
    um commit a mais/a menos é curável por re-export. Logo, um commit git DIRETO best-effort basta.
    Se um dia o provider nativo rodar DENTRO de um run, um efeito de outbox run-scoped pode
    substituir isto.

    ``push`` é OPCIONAL e DESLIGADO por default: commitar localmente já dá história git ao espelho;
    empurrar toca o remoto (voltado-pra-fora, espírito do D7), então fica off por padrão e só liga
    por flag. O push é um passo SEPARADO e também best-effort (nunca levanta além do ``Result``)."""

    def __init__(self, fs: FsIssueMirror, git: MirrorGit, *, push: bool = False) -> None:
        self._fs = fs
        self._git = git
        self._push = push

    def repo_root(self, repo: str) -> str:
        """Diretório do checkout do repo-alvo (``<root>/<repo>``) — o ``cwd`` do git. Exposto p/
        o teste assertar o escopo do commit."""
        return str(self._fs._root / repo)

    def rel_path(self, number: int) -> str:
        """Caminho do espelho RELATIVO ao ``repo_root`` (``.roboto/issues/NNNN.md``) — o único
        path que o commit toca. Exposto p/ o teste assertar o escopo."""
        return str(Path(".roboto") / "issues" / f"{number:04d}.md")

    async def write(self, repo: str, number: int, markdown: str) -> Result[None, Error]:
        fs_res = await self._fs.write(repo, number, markdown)
        if isinstance(fs_res, Err):
            return fs_res  # disco falhou → nada a commitar; propaga o erro do fs
        repo_root = self.repo_root(repo)
        rel_path = self.rel_path(number)
        message = f"chore(issues): espelho da issue nativa #{number}"
        commit_res = await self._git.commit_paths(repo_root, [rel_path], message)
        if isinstance(commit_res, Err):
            # git best-effort: loga e segue — o disco JÁ gravou (a verdade é o pg, §8.3).
            _log.warning("commit do espelho #%d falhou (ignorado): %s", number, commit_res.error)
            return Ok(None)
        if self._push:
            push_res = await self._git.push(repo_root)
            if isinstance(push_res, Err):
                _log.warning("push do espelho #%d falhou (ignorado): %s", number, push_res.error)
        return Ok(None)
