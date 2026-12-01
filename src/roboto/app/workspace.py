"""Provisiona o ``/work``: clona os repos-alvo (se faltarem) e seta a identidade git do fleet.

A imagem principal (compose) NÃO tem o entrypoint do ``poc/`` que clona o repo — sem isto o ciclo do
motor (impl/correct/refine) falha na hora com ``No such file or directory: /work/<owner>/<repo>``.
Este módulo é chamado no boot quando há motor: garante o clone via ``GITHUB_API_TOKEN``
(``x-access-token`` no https, serve repo privado) e fixa ``user.name/email`` (os commits do motor
não podem ir como "Claude Code" — ver AGENTS.md).

O ``/work`` em si precisa existir e ser gravável pelo usuário ``roboto`` (criado no Dockerfile como
root); aqui só criamos os subdiretórios ``<owner>/`` dentro dele.
"""

from __future__ import annotations

import asyncio
import os

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

FLEET_GIT_NAME = "roboto fleet"
FLEET_GIT_EMAIL = "fleet@roboto.local"


def clone_url(repo: str, token: str) -> str:
    """URL https com credencial embutida (``x-access-token``) p/ clonar repo privado. ``repo`` é
    ``owner/name``. NUNCA logar o resultado (contém o token)."""
    return f"https://x-access-token:{token}@github.com/{repo}.git"


def _redact(text: str, token: str) -> str:
    """Remove o token de uma saída (ex.: erro do git que ecoa a URL) antes de propagar/logar."""
    return text.replace(token, "***") if token else text


def _is_cloned(dest: str) -> bool:
    """Síncrono (filesystem) — chamado via to_thread p/ não bloquear o loop async."""
    return os.path.isdir(os.path.join(dest, ".git"))


def _make_parent(dest: str) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)


async def ensure_repo_cloned(
    repo: str,
    *,
    token: str,
    workdir_root: str = "/work",
    git_name: str = FLEET_GIT_NAME,
    git_email: str = FLEET_GIT_EMAIL,
) -> Result[str, Error]:
    """Garante ``{workdir_root}/{repo}`` clonado (idempotente) + identidade do fleet. Devolve o
    path. Já clonado (tem ``.git``) → no-op. Erro do git é propagado com o token redigido."""
    dest = f"{workdir_root.rstrip('/')}/{repo}"
    if await asyncio.to_thread(_is_cloned, dest):
        return Ok(dest)  # já clonado
    if not token:
        return Err(Error("git", f"sem GITHUB_API_TOKEN p/ clonar {repo}"))
    await asyncio.to_thread(_make_parent, dest)
    # clone COMPLETO (sem --depth/--single-branch): o ciclo de `correct` precisa dar checkout no
    # branch do PR (ex.: roboto/run-1066). Com shallow+single-branch o refspec só rastreia o default
    # → `fetch origin <branch>` não cria `origin/<branch>` e o checkout falha ("not a commit").
    proc = await asyncio.create_subprocess_exec(
        "git", "clone", clone_url(repo, token), dest,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    if proc.returncode != 0:
        detail = _redact(err.decode(errors="replace"), token)[:300]
        return Err(Error("git", f"clone de {repo} falhou: {detail}"))
    # identidade do fleet (commits NÃO vão como o motor/Claude) — best-effort
    for key, value in (("user.name", git_name), ("user.email", git_email)):
        ident = await asyncio.create_subprocess_exec("git", "-C", dest, "config", key, value)
        await ident.wait()
    return Ok(dest)


def run_worktree_path(repo: str, run_id: int, workdir_root: str = "/work") -> str:
    """Path do worktree ISOLADO de um run: ``{root}/.worktrees/{repo}/run-{id}``. Fora de
    ``{root}/{repo}`` (o clone principal) p/ não colidir com ele nem com outros runs."""
    return f"{workdir_root.rstrip('/')}/.worktrees/{repo}/run-{run_id}"


async def _git_rc(cwd: str, *args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", cwd, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    return (proc.returncode or 0), (err.decode(errors="replace") + out.decode(errors="replace"))


async def remove_run_worktree(repo: str, run_id: int, *, workdir_root: str = "/work") -> None:
    """Remove o worktree do run (best-effort) + prune dos metadados. Chamar no fim do tick p/ não
    acumular worktrees em disco. Idempotente: worktree inexistente é no-op."""
    main = f"{workdir_root.rstrip('/')}/{repo}"
    wt = run_worktree_path(repo, run_id, workdir_root)
    if not await asyncio.to_thread(os.path.isdir, main):
        return
    await _git_rc(main, "worktree", "remove", "--force", wt)
    await _git_rc(main, "worktree", "prune")


async def ensure_run_worktree(
    repo: str,
    run_id: int,
    *,
    base: str,
    token: str,
    workdir_root: str = "/work",
    git_name: str = FLEET_GIT_NAME,
    git_email: str = FLEET_GIT_EMAIL,
) -> Result[str, Error]:
    """Worktree git ISOLADO por run, criado do clone principal, na branch ``roboto/run-{id}`` a
    partir de ``origin/{base}``. Resolve a CONTENÇÃO: runs de issues diferentes rodam concorrentes
    e, no clone único compartilhado, se atropelavam (reset_to_base/prepare_branch stompa a árvore →
    PR contaminado). Cada run na sua árvore, compartilhando os objetos do ``.git``. Idempotente
    (remove um worktree velho do mesmo id antes de recriar). Erro do git vai com o token oculto."""
    main = f"{workdir_root.rstrip('/')}/{repo}"
    if not await asyncio.to_thread(_is_cloned, main):
        cloned = await ensure_repo_cloned(
            repo, token=token, workdir_root=workdir_root, git_name=git_name, git_email=git_email
        )
        if isinstance(cloned, Err):
            return cloned
    wt = run_worktree_path(repo, run_id, workdir_root)
    await remove_run_worktree(repo, run_id, workdir_root=workdir_root)  # limpa um resto do mesmo id
    rc, err = await _git_rc(main, "fetch", "origin", base)  # remote já tem o token embutido
    if rc != 0:
        return Err(Error("git", f"fetch {base} falhou: {_redact(err, token)[:200]}"))
    await asyncio.to_thread(_make_parent, wt)
    rc, err = await _git_rc(
        main, "worktree", "add", "--force", "-B", f"roboto/run-{run_id}", wt, f"origin/{base}"
    )
    if rc != 0:
        return Err(Error("git", f"worktree add falhou: {_redact(err, token)[:200]}"))
    for key, value in (("user.name", git_name), ("user.email", git_email)):
        await _git_rc(wt, "config", key, value)
    # anti-co-autor NO WORKTREE: o repo-alvo sobrescreve core.hooksPath (ex.: `.githooks` do husky)
    # → o hook GLOBAL não roda nos commits do motor. Instala o stripper no hooksPath efetivo do
    # worktree (cada worktree tem o seu .githooks). Belt-and-suspenders com o strip no push.
    from roboto.app.commit_hygiene import install_repo_hook

    try:
        await asyncio.to_thread(install_repo_hook, wt)
    except Exception:  # noqa: BLE001 — best-effort; o strip_coauthors no push é a garantia real
        pass
    return Ok(wt)
