"""Auto-merge Nível 2 (#376): o MOTOR resolve conflito de CONTEÚDO — com review obrigatório.

O Nível 1 (#374) resolve fila trivial (behind / só-índice) via `update-branch` do GitHub. Conflito
de conteúdo real (mesmas linhas, ou colisão semântica como o nº de ADR do #530) o GitHub recusa
(422) → antes só escalava. Aqui o motor edita os marcadores `<<<<<<<` na branch do PR. Dois
INVARIANTES duros, porque merge errado é PIOR que PR parado:

1. **Nunca empurrar com marcador restante** — `has_conflict_markers` barra; sobrou → `merge --abort`
   + escala (não deixa a árvore num merge pela metade nem força-push um `<<<<<<<`).
2. **Resolução do motor SEMPRE passa por review** — o fluxo zera `approved` (o ciclo normal de
   review≠autor + CI valida antes de qualquer merge). A máquina resolve; o harness verifica.

Determinístico onde dá (detecção/guard puros); o motor só edita o conteúdo, atrás de um Protocol.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Protocol

from roboto.issues.port import Forge, PrId
from roboto.result import Result

_log = logging.getLogger(__name__)

_MARKERS = ("<<<<<<<", "=======", ">>>>>>>")

CONFLICT_SYSTEM = (
    "Você resolve CONFLITOS DE MERGE do git. Recebe arquivos com marcadores `<<<<<<< HEAD` / "
    "`=======` / `>>>>>>>`. Para CADA arquivo, produza a versão final CORRETA que integra as duas "
    "intenções — NÃO escolha um lado cegamente. Regras: (a) remova TODOS os marcadores; (b) em "
    "índices/listas (README, índice de ADR), MANTENHA as duas entradas; (c) em colisão de NÚMERO "
    "(dois ADR 0075), renumere o mais novo e ATUALIZE as referências; (d) em lógica de código, "
    "integre as duas mudanças preservando o comportamento de ambas. Ao terminar, NÃO pode sobrar "
    "nenhum marcador. Se não tiver certeza de um arquivo, deixe-o com os marcadores (o harness "
    "aborta e escala — melhor que resolver errado)."
)


def has_conflict_markers(text: str) -> bool:
    """INVARIANTE 1 (puro): o texto ainda tem marcador de conflito git? Barra o commit/push de uma
    resolução incompleta. Checa início de linha (não um `=======` legítimo no meio de doc markdown:
    marcador de conflito é `<<<<<<< `/`>>>>>>> ` com espaço+ref, e `=======` sozinho na linha)."""
    for line in text.splitlines():
        s = line.rstrip()
        if s.startswith(("<<<<<<< ", ">>>>>>> ")) or s == "=======":
            return True
    return False


def any_markers_left(files: dict[str, str]) -> list[str]:
    """Dos arquivos resolvidos (path→conteúdo), quais ainda têm marcador. Vazio = pode commitar."""
    return sorted(p for p, txt in files.items() if has_conflict_markers(txt))


class ConflictGit(Protocol):
    async def checkout_remote(self, name: str) -> None: ...
    async def merge_base_into_head(self, base: str) -> list[str]: ...
    async def merge_abort(self) -> None: ...
    async def commit_all(self, message: str) -> None: ...
    async def strip_coauthors(self, base: str) -> None: ...
    async def push(self, name: str) -> None: ...


class ConflictResolver(Protocol):
    # resolve os marcadores dos `files` (path→conteúdo-conflituoso) no worktree; devolve path→novo
    # conteúdo (o chamador grava + re-checa o guard). Real = motor (drive_turn); teste = stub.
    async def resolve(self, files: dict[str, str]) -> Result[dict[str, str], object]: ...


class FileIO(Protocol):
    def read(self, path: str) -> str: ...
    def write(self, path: str, content: str) -> None: ...
    def exists(self, path: str) -> bool: ...


async def resolve_conflict(
    *, git: ConflictGit, fileio: FileIO, resolver: ConflictResolver,
    branch: str, base: str,
) -> tuple[str, list[str]]:
    """Orquestra a resolução de conflito de UM PR. Retorna (status, arquivos):
    - ``clean``: `merge` da base não deu conflito (só-behind) → já empurrado, pronto p/ review;
    - ``resolved``: o motor resolveu, guard passou, empurrado → vai pro review (approved zerado);
    - ``escalate``: motor falhou OU sobrou marcador → `merge --abort`, nada empurrado, chama humano.
    """
    await git.checkout_remote(branch)
    try:
        conflicted = await git.merge_base_into_head(base)
    except Exception as exc:  # noqa: BLE001 — merge falhou por erro REAL (árvore suja/índice, M5):
        # não é "só-behind limpo". Aborta e escala em vez de empurrar um estado não-pretendido.
        await git.merge_abort()
        _log.warning("conflict-resolve: merge falhou em %s — abort+escala (%s)", branch, exc)
        return "escalate", []
    if not conflicted:
        # só-behind: o merge limpou; empurra a branch atualizada (review/CI seguem o fluxo normal)
        await git.strip_coauthors(base)
        await git.push(branch)
        return "clean", []
    before = {p: fileio.read(p) for p in conflicted}
    res = await resolver.resolve(before)
    if not _ok(res):
        await git.merge_abort()
        _log.warning("conflict-resolve: motor falhou em %s — abort + escala", branch)
        return "escalate", conflicted
    resolved = _value(res)
    for p, txt in resolved.items():
        fileio.write(p, txt)
    # INVARIANTE 1 (duas checagens, porque merge errado > PR parado):
    # (a) todo arquivo em conflito tem de EXISTIR no disco resolvido — um conflito modify/delete
    #     (um lado apagou) que o motor deixou ausente era lido como "" e passava como "limpo" (B1).
    #     Ausente = não sei resolver com segurança → aborta e escala.
    missing = sorted(p for p in conflicted if not fileio.exists(p))
    if missing:
        await git.merge_abort()
        _log.warning("conflict-resolve: arquivo em conflito ausente no disco %s — abort + escala",
                     missing)
        return "escalate", missing
    # (b) nenhum marcador pode sobrar (relê do disco o que ficou gravado).
    final = {p: fileio.read(p) for p in conflicted}
    left = any_markers_left(final)
    if left:
        await git.merge_abort()
        _log.warning("conflict-resolve: marcador restante em %s — abort + escala", left)
        return "escalate", left
    await git.commit_all(f"merge {base} em {branch}: resolve conflito (auto, revisar)")
    await git.strip_coauthors(base)
    await git.push(branch)
    _log.info("conflict-resolve: %s resolvido e empurrado → review", branch)
    return "resolved", conflicted


def _ok(res: Result[dict[str, str], object]) -> bool:
    from roboto.result import Ok

    return isinstance(res, Ok)


def _value(res: Result[dict[str, str], object]) -> dict[str, str]:
    return res.value  # type: ignore[union-attr]


# --- wiring com o motor real (glue; a lógica testável vive em resolve_conflict acima) -----------


class _OsFileIO:
    """FileIO em disco, com cwd no worktree. Paths vêm do git (relativos ao repo)."""

    def __init__(self, workdir: str) -> None:
        self._wd = workdir

    def read(self, path: str) -> str:
        import os

        full = os.path.join(self._wd, path)
        try:
            with open(full, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def write(self, path: str, content: str) -> None:
        import os

        with open(os.path.join(self._wd, path), "w", encoding="utf-8") as f:
            f.write(content)

    def exists(self, path: str) -> bool:
        import os

        return os.path.isfile(os.path.join(self._wd, path))


class _EngineResolver:
    """ConflictResolver real: roda o MOTOR (drive_turn) com o prompt de resolução; o motor edita os
    arquivos NO DISCO (tools Write/Edit) e nós relemos. Falha do motor → Err (o chamador aborta)."""

    def __init__(self, engine: object, store: object, run: object, chat_id: str, fileio: FileIO):
        self._engine, self._store, self._run = engine, store, run
        self._chat_id, self._fileio = chat_id, fileio

    async def resolve(self, files: dict[str, str]) -> Result[dict[str, str], object]:
        from datetime import UTC, datetime

        from roboto.app.engine_loop import drive_turn
        from roboto.result import Err, Ok

        lista = "\n".join(f"- {p}" for p in files)
        prompt = (
            f"{CONFLICT_SYSTEM}\n\nArquivos em conflito no merge (resolva TODOS, removendo os "
            f"marcadores):\n{lista}\n\nEdite os arquivos no worktree. Não deixe nenhum "
            "marcador `<<<<<<<`/`=======`/`>>>>>>>`."
        )
        res = await drive_turn(
            self._engine, self._store, run=self._run,  # type: ignore[arg-type]
            chat_id=self._chat_id, now=datetime.now(UTC), prompt=prompt,
        )
        if isinstance(res, Err):
            return Err(res.error)
        return Ok({p: self._fileio.read(p) for p in files})  # relê o que o motor gravou


async def process_conflict_tick(
    github: Forge, store: object, engine: object, *, tenant: str, workdir_root: str,
    chat_id: str, base: str = "main", repo_bases: Mapping[str, str] | None = None,
    lease_seconds: int = 3600,
) -> None:
    """Nível 2 (#376): claima um run ``agent='conflict'`` (issue_id = nº do PR), resolve o conflito
    com o motor e empurra — SEM auto-merge (o ciclo normal de review/CI valida). Escala se o motor
    falhar ou sobrar marcador. Glue fino (não tier-1): a decisão/guards vivem em
    ``resolve_conflict``."""
    from datetime import datetime

    from roboto.app.git_ops import SubprocessGit, resolve_base
    from roboto.orchestrator.model import RunState
    from roboto.result import Ok

    moment = datetime.now(__import__("datetime").UTC)
    run = await store.claim_next_queued(tenant, moment, lease_seconds, agent="conflict")  # type: ignore[attr-defined]
    if run is None:
        return
    if not run.issue_id.isdigit():
        await store.set_state(run.id, RunState.FAILED, moment)  # type: ignore[attr-defined]
        return
    import dataclasses

    pr_number = int(run.issue_id)
    workdir = f"{workdir_root}/{run.repo}"
    git = SubprocessGit(workdir)
    eff_base = await resolve_base(run.repo, repo_bases, base, git.default_branch)
    fileio = _OsFileIO(workdir)
    # INVARIANTE 2 / raça (#382 M6): zera `approved` JÁ no CLAIM (não no fim). Enquanto o conflito
    # está sendo resolvido, o laço de auto-merge (90s) NÃO pode ver `approved=True` e mergear a
    # branch que este run está editando. Re-aprovação vem só do review, depois do push.
    prev0 = await store.get_pr_state(tenant, run.repo, pr_number)  # type: ignore[attr-defined]
    if prev0 is not None and prev0.approved:
        await store.set_pr_state(  # type: ignore[attr-defined]
            tenant, run.repo, pr_number, dataclasses.replace(prev0, approved=False)
        )
    head = await github.get_pr_head(PrId.github(run.repo, pr_number))
    if not isinstance(head, Ok) or not head.value:
        await store.set_state(run.id, RunState.FAILED, moment)  # type: ignore[attr-defined]
        return
    resolver = _EngineResolver(engine, store, run, chat_id, fileio)
    status, files = await resolve_conflict(
        git=git, fileio=fileio, resolver=resolver, branch=head.value, base=eff_base,
    )
    if status == "escalate":
        await github.comment_pr(
            PrId.github(run.repo, pr_number),
            "⚠️ **conflito de merge que não resolvi sozinho — precisa de humano.** Tentei integrar "
            f"a base `{eff_base}` mas o conflito é semântico demais. Resolva à mão.",
        )
        await store.set_state(run.id, RunState.FAILED, moment)  # type: ignore[attr-defined]
        return
    # resolvido/clean: branch atualizada. `approved` já foi zerado no claim (acima) → o review
    # fresco é quem re-aprova (INVARIANTE 2 — resolução de máquina NÃO entra sem review).
    await store.append_session_event(  # type: ignore[attr-defined]
        run.tenant, run.id, "message", moment,
        text=f"🔀 conflito com `{eff_base}` resolvido e empurrado ({status}). Vai pro review antes "
        "de qualquer merge (resolução de máquina não entra sem revisão).",
    )
    await store.set_state(run.id, RunState.DONE, moment)  # type: ignore[attr-defined]
