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
