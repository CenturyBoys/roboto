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
import logging
import os
import re
import shutil

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

FLEET_GIT_NAME = "roboto fleet"
FLEET_GIT_EMAIL = "fleet@roboto.local"


def clone_url(
    repo: str, token: str, *, forge: str = "github", host: str = "", transport: str = "https"
) -> str:
    """URL p/ clonar/empurrar repo privado, POR FORGE (Trilha Q) e POR TRANSPORTE (#455 PART 2).
    ``repo`` é ``owner/name``; ``host`` vazio = host default do forge (self-hosted/Enterprise
    sobrescreve). NUNCA logar o resultado no https (contém o token).

    - ``transport="ssh"`` → forma SSH ``git@{host|github.com}:{repo}.git`` (a auth é a deploy key do
      ``GIT_SSH_COMMAND``; NÃO embute token — mesma forma p/ github/gitlab, muda só o host).
    - ``transport="https"`` (default, byte-idêntico a hoje):
      - ``github`` → ``https://x-access-token:{token}@{host|github.com}/{repo}.git`` (userinfo
        ``x-access-token`` é específico do GitHub).
      - ``gitlab`` → ``https://oauth2:{token}@{host|gitlab.com}/{repo}.git`` (PAT do GitLab sobre
        https usa o userinfo ``oauth2:<token>`` — ver docs.gitlab.com, clone-with-token).
    - forge desconhecido (no https) → ``ValueError`` listando os conhecidos."""
    if transport == "ssh":
        from roboto.app.ssh_key import ssh_clone_url

        return ssh_clone_url(repo, host=host)
    if forge == "github":
        return f"https://x-access-token:{token}@{host or 'github.com'}/{repo}.git"
    if forge == "gitlab":
        return f"https://oauth2:{token}@{host or 'gitlab.com'}/{repo}.git"
    raise ValueError(f"forge desconhecido: {forge!r} (conhecidos: github, gitlab)")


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
    forge: str = "github",
    host: str = "",
    transport: str = "https",
    workdir_root: str = "/work",
    git_name: str = FLEET_GIT_NAME,
    git_email: str = FLEET_GIT_EMAIL,
) -> Result[str, Error]:
    """Garante ``{workdir_root}/{repo}`` clonado (idempotente) + identidade do fleet. Devolve o
    path. Já clonado (tem ``.git``) → no-op. Erro do git é propagado com o token redigido.

    ``transport="ssh"`` usa o remote ``git@host:repo.git`` (auth pela deploy key do
    ``GIT_SSH_COMMAND`` setado no boot); default ``https`` embute o token na URL (como hoje)."""
    dest = f"{workdir_root.rstrip('/')}/{repo}"
    if await asyncio.to_thread(_is_cloned, dest):
        return Ok(dest)  # já clonado
    # no SSH a auth é a chave (GIT_SSH_COMMAND), NÃO o token — não exigir token p/ clonar.
    if transport != "ssh" and not token:
        return Err(Error("git", f"sem GITHUB_API_TOKEN p/ clonar {repo}"))
    await asyncio.to_thread(_make_parent, dest)
    # clone COMPLETO (sem --depth/--single-branch): o ciclo de `correct` precisa dar checkout no
    # branch do PR (ex.: roboto/run-1066). Com shallow+single-branch o refspec só rastreia o default
    # → `fetch origin <branch>` não cria `origin/<branch>` e o checkout falha ("not a commit").
    proc = await asyncio.create_subprocess_exec(
        "git", "clone", clone_url(repo, token, forge=forge, host=host, transport=transport), dest,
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


def _node_install_cmd(wt: str) -> tuple[str, ...]:
    """Comando de install Node pelo lockfile presente no worktree (vazio = sem deps Node). Puro/
    testável. prefer-offline usa o store/cache já populado pelo clone principal → rápido."""
    if os.path.isfile(os.path.join(wt, "pnpm-lock.yaml")):
        return ("pnpm", "install", "--frozen-lockfile", "--prefer-offline")
    if os.path.isfile(os.path.join(wt, "package-lock.json")):
        return ("npm", "ci", "--prefer-offline", "--no-audit")
    if os.path.isfile(os.path.join(wt, "yarn.lock")):
        return ("yarn", "install", "--frozen-lockfile")
    return ()


async def _install_node_deps(wt: str, token: str) -> str:
    """Instala as deps Node NO WORKTREE (pnpm/npm/yarn pelo lockfile). Monorepos pnpm EXIGEM isto:
    os pacotes internos (@org/x) têm de resolver p/ os `packages/` do PRÓPRIO worktree, senão o
    código novo não enxerga seus próprios exports. Devolve "" (ok/nada a fazer) ou o erro redigido —
    best-effort: o chamador NÃO derruba o worktree por causa disto."""
    cmd = await asyncio.to_thread(_node_install_cmd, wt)
    if not cmd:
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=wt, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await asyncio.wait_for(proc.communicate(), timeout=600)
    except (OSError, TimeoutError) as exc:
        return _redact(str(exc) or type(exc).__name__, token)[:200]
    if (proc.returncode or 0) != 0:
        return _redact(err.decode(errors="replace"), token)[:300]
    return ""


async def _git_rc(cwd: str, *args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", cwd, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    return (proc.returncode or 0), (err.decode(errors="replace") + out.decode(errors="replace"))


async def remove_run_worktree(repo: str, run_id: int, *, workdir_root: str = "/work") -> None:
    """Remove o worktree do run (best-effort) + prune dos metadados. Chamar no fim do tick E ao
    reapar um zumbi p/ não acumular worktrees nem prender a branch `roboto/run-<id>`. Idempotente:
    worktree inexistente é no-op. Se o git já DESREGISTROU o worktree mas o DIRETÓRIO sobrou (vaza
    invisível ao `worktree list` — ex.: branch deletada no merge), apaga o dir na marra — senão
    prende o checkout da branch pra sempre e o reaper por-registro nunca o vê."""
    main = f"{workdir_root.rstrip('/')}/{repo}"
    wt = run_worktree_path(repo, run_id, workdir_root)
    if await asyncio.to_thread(os.path.isdir, main):
        await _git_rc(main, "worktree", "remove", "--force", wt)
        await _git_rc(main, "worktree", "prune")
    if await asyncio.to_thread(os.path.isdir, wt):  # dir sobreviveu (desregistrado) → apaga
        await asyncio.to_thread(shutil.rmtree, wt, True)  # ignore_errors=True


# --- reaper de worktrees órfãos (anti-contenção, #368) ----------------------------------------
# Um worktree por-run vaza quando o run termina sem passar pelo `finally` do tick (processo morto no
# rebuild, kill, falha antes do try). Como ``/work`` é volume persistente, os worktrees SOBREVIVEM
# ao restart enquanto os runs viram terminal no DB → acumulam e prendem a branch ``roboto/run-<id>``
# (o ``correct`` colide ao dar checkout dela). O reaper recolhe o worktree de todo run NÃO-ativo.

_WT_RUN = re.compile(r"/\.worktrees/.+/run-(\d+)/?$")


async def list_run_worktrees(repo: str, *, workdir_root: str = "/work") -> list[int]:
    """IDs dos runs com worktree ISOLADO existente, lendo o ``git worktree list --porcelain`` do
    clone principal. Vazio se o repo não está clonado ou o git falha (best-effort)."""
    main = f"{workdir_root.rstrip('/')}/{repo}"
    if not await asyncio.to_thread(_is_cloned, main):
        return []
    rc, out = await _git_rc(main, "worktree", "list", "--porcelain")
    ids: list[int] = []
    if rc == 0:
        for line in out.splitlines():
            if line.startswith("worktree "):
                m = _WT_RUN.search(line[len("worktree "):].strip())
                if m:
                    ids.append(int(m.group(1)))
    # UNE os diretórios run-* FISICAMENTE presentes: um worktree desregistrado do git (branch
    # deletada no merge) some do `worktree list` mas o dir fica — invisível ao reaper e prende o
    # checkout. Varrer o disco garante que o reaper recolha esses órfãos também (modo B).
    base = f"{workdir_root.rstrip('/')}/.worktrees/{repo}"
    try:
        for name in await asyncio.to_thread(os.listdir, base):
            m = re.fullmatch(r"run-(\d+)", name)
            if m is None:
                continue
            if await asyncio.to_thread(os.path.isdir, os.path.join(base, name)):
                ids.append(int(m.group(1)))
    except OSError:
        pass  # base ausente / ilegível → só as registradas
    return sorted(set(ids))


def worktrees_to_reap(existing: list[int], active: set[int]) -> list[int]:
    """DECISÃO pura: recolher o worktree de todo run que NÃO está ativo. ``active`` = ids de runs
    que ainda podem tocar a árvore (queued/running/verifying/waiting); o resto (terminal ou ausente
    do DB) é órfão. Ordenado + dedup."""
    return sorted({i for i in existing if i not in active})


async def reconcile_worktrees(
    repo: str, active_run_ids: set[int], *, workdir_root: str = "/work"
) -> list[int]:
    """Recolhe os worktrees órfãos do ``repo`` (run terminal/ausente). Idempotente; devolve os ids
    recolhidos. Chamar no BOOT (zumbis do rebuild) e periodicamente."""
    existing = await list_run_worktrees(repo, workdir_root=workdir_root)
    reap = worktrees_to_reap(existing, active_run_ids)
    for rid in reap:
        await remove_run_worktree(repo, rid, workdir_root=workdir_root)
    return reap


# --- reaper de clones principais órfãos (#471) ------------------------------------------------
# Um clone principal {root}/{owner}/{repo} vaza quando o repo sai de config.repos (tenant
# descomissionado ou repo removido). Como /work é volume persistente, o clone sobrevive para
# sempre — ocupa disco e nenhum reaper o tocava. As funções abaixo cobrem esta lacuna.


async def list_orphan_clones(
    active_repos: set[str],
    *,
    workdir_root: str = "/work",
) -> list[str]:
    """Clones em /work que NÃO correspondem a nenhum repo ativo (candidatos a remoção).

    Varre dois níveis (``owner/`` → ``owner/repo/``) e devolve apenas os paths onde ``.git``
    existe mas o repo não está em ``active_repos``. Devolve ``"owner/name"`` — sempre dois
    segmentos, sem barra inicial. Best-effort: ``workdir_root`` ausente ou ilegível retorna
    ``[]`` sem lançar exceção; erros de leitura por-owner são logados em WARNING e pulados
    (lista parcial). Não produz paths com ``..`` — só lê o que o OS lista diretamente."""
    log = logging.getLogger(__name__)
    root = workdir_root.rstrip("/")
    orphans: list[str] = []
    try:
        owners = await asyncio.to_thread(os.listdir, root)
    except OSError as exc:
        log.warning("clone-reaper: não conseguiu listar %s — %s", root, exc)
        return []
    for owner in owners:
        # ignora o diretório especial .worktrees (worktrees por-run, não clones principais)
        if owner.startswith("."):
            continue
        owner_dir = os.path.join(root, owner)
        try:
            names = await asyncio.to_thread(os.listdir, owner_dir)
        except OSError as exc:
            log.warning("clone-reaper: não conseguiu listar %s — %s", owner_dir, exc)
            continue
        for name in names:
            repo = f"{owner}/{name}"
            if repo in active_repos:
                continue
            clone_dir = os.path.join(owner_dir, name)
            if await asyncio.to_thread(_is_cloned, clone_dir):
                orphans.append(repo)
    return sorted(orphans)


def orphan_clones_to_remove(
    orphans: list[str], repos_with_active_run: set[str]
) -> list[str]:
    """DECISÃO pura: remover apenas os clones órfãos que NÃO têm run ativo.
    ``repos_with_active_run`` contém ``"owner/repo"`` de qualquer run não-terminal;
    guard determinístico obrigatório."""
    return sorted(r for r in orphans if r not in repos_with_active_run)


async def remove_orphan_clone(
    repo: str,
    *,
    workdir_root: str = "/work",
) -> None:
    """Remove o clone principal + todos os worktrees do repo (best-effort, idempotente).

    Executa ``git worktree prune`` + remoção dos worktrees em ``.worktrees/{repo}/`` ANTES de
    apagar o clone principal — garante que o git não deixe metadados soltos. Chamada em
    diretório já removido é no-op (sem erro). Erros de remoção são logados em WARNING e não
    interrompem a remoção do clone principal (best-effort em cada passo)."""
    log = logging.getLogger(__name__)
    # guard: repo deve ser exatamente "owner/name" — rejeita paths malformados (ex.: "../x")
    # antes de qualquer operação de disco para evitar path traversal acidental.
    parts = repo.split("/")
    if len(parts) != 2 or not all(p and p != ".." for p in parts):
        log.warning("clone-reaper: repo com formato inválido ignorado: %r", repo)
        return
    root = workdir_root.rstrip("/")
    main = f"{root}/{repo}"
    # remove os worktrees registrados no git antes de apagar o clone (evita metadados soltos)
    if await asyncio.to_thread(_is_cloned, main):
        await _git_rc(main, "worktree", "prune")
    # apaga o diretório .worktrees/{repo}/ (worktrees físicos, registrados ou não)
    wt_base = f"{root}/.worktrees/{repo}"
    if await asyncio.to_thread(os.path.isdir, wt_base):
        try:
            await asyncio.to_thread(shutil.rmtree, wt_base)
        except OSError as exc:
            # best-effort: loga e segue para remover o clone (não abandona por worktrees)
            log.warning("clone-reaper: falha ao remover worktrees de %s — %s", repo, exc)
    # apaga o clone principal — idempotente se já ausente
    if await asyncio.to_thread(os.path.isdir, main):
        try:
            await asyncio.to_thread(shutil.rmtree, main)
        except OSError as exc:
            log.warning("clone-reaper: falha ao remover clone de %s — %s", repo, exc)


async def reconcile_clones(
    active_repos: set[str],
    active_run_repos: set[str],
    *,
    workdir_root: str = "/work",
) -> list[str]:
    """Decisão + execução do reaper de clones principais. Devolve a lista de repos removidos.

    Nunca remove um clone com run ativo, mesmo que o repo não esteja mais em ``config.repos``
    (guard determinístico). ``active_run_repos`` = ``"owner/repo"`` dos runs não-terminais."""
    orphans = await list_orphan_clones(active_repos, workdir_root=workdir_root)
    to_remove = orphan_clones_to_remove(orphans, active_run_repos)
    for repo in to_remove:
        await remove_orphan_clone(repo, workdir_root=workdir_root)
    return to_remove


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
    # DEPS NO WORKTREE (isolado + correto): o worktree nasce sem node_modules (gitignored) e a
    # target_env PULA o install (trata como "deps já instaladas"). No clone compartilhado valia; no
    # worktree QUEBRA — o modelo improvisa symlink pro clone principal e os pacotes internos do
    # monorepo resolvem p/ o código VELHO (bug do #289). Instalamos aqui: rápido pelo store já
    # populado. Best-effort (se falhar, o CI local pega e a escada do gerente cobre).
    if os.environ.get("ROBOTO_WORKTREE_INSTALL", "1").lower() not in ("0", "off", "false", "no"):
        cmd = await asyncio.to_thread(_node_install_cmd, wt)
        if cmd:
            print(f"[worktree] run {run_id}: subindo deps ({cmd[0]})…", flush=True)
            erro = await _install_node_deps(wt, token)
            print(
                f"[worktree] run {run_id}: deps {'FALHOU: ' + erro if erro else 'ok ✓'}",
                flush=True,
            )
    return Ok(wt)
