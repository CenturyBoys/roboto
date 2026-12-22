"""SubprocessGit: falhas de git NÃO podem ser engolidas (push/checkout levantam GitError)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from roboto.app.git_ops import GitError, SubprocessGit, worktree_holder_path

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")


def _init_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)
    (path / "a.txt").write_text("x")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)


async def test_push_raises_when_remote_missing(tmp_path: Path) -> None:
    # sem remote 'origin' configurado → push falha; antes isso era engolido e virava 422 no open_pr
    _init_repo(tmp_path)
    git = SubprocessGit(str(tmp_path))
    with pytest.raises(GitError) as exc:
        await git.push("roboto/run-1")
    assert "push" in str(exc.value)  # mensagem aponta o comando que falhou


async def test_git_pendurado_estoura_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # anti-pendura (#618): um git que trava → GitError por TIMEOUT (não fica preso). Força um
    # timeout minúsculo e roda um comando que bloqueia (`git -c alias.z='!sleep 5' z`).
    import roboto.app.git_ops as gops

    _init_repo(tmp_path)
    monkeypatch.setattr(gops, "_GIT_TIMEOUT", 0.3)
    git = SubprocessGit(str(tmp_path))
    with pytest.raises(GitError) as exc:
        await git._exec("-c", "alias.z=!sleep 5", "z")  # git que trava 5s > timeout 0.3s
    assert "pendurou" in str(exc.value)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False,
    ).stdout


def _repo_with_remote_on_main(tmp_path: Path) -> Path:
    """Repo com origin (bare) em `main`, 1 commit base pushado. Sync (fora do corpo async)."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], check=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    _git(repo, "branch", "-M", "main")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main")
    return repo


def _commit_with_coauthor(repo: Path) -> None:
    (repo / "b.txt").write_text("y")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: x\n\nCo-Authored-By: Claude 4.6 <noreply@anthropic.com>")


async def test_strip_coauthors_remove_trailer_de_ia(tmp_path: Path) -> None:
    # GARANTIA anti-co-autor do harness: reescreve origin/base..HEAD tirando o Co-Authored-By de IA.
    repo = _repo_with_remote_on_main(tmp_path)
    _commit_with_coauthor(repo)
    await SubprocessGit(str(repo)).strip_coauthors("main")
    msg = _git(repo, "log", "-1", "--pretty=%B")
    assert "Co-Authored-By" not in msg and "Claude" not in msg  # trailer de IA removido
    assert "feat: x" in msg  # resto preservado


async def test_strip_coauthors_noop_sem_commit_a_frente(tmp_path: Path) -> None:
    repo = _repo_with_remote_on_main(tmp_path)
    head_antes = _git(repo, "rev-parse", "HEAD").strip()
    await SubprocessGit(str(repo)).strip_coauthors("main")  # nada à frente → no-op
    assert _git(repo, "rev-parse", "HEAD").strip() == head_antes  # não reescreveu nada


async def test_checkout_remote_raises_when_branch_absent(tmp_path: Path) -> None:
    # fetch de uma branch remota inexistente (sem origin) → levanta, não segue no estado errado
    _init_repo(tmp_path)
    git = SubprocessGit(str(tmp_path))
    with pytest.raises(GitError):
        await git.checkout_remote("roboto/nao-existe")


def _install_failing_hook(path: Path) -> None:
    hooks = path / ".githooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text('#!/bin/sh\necho "lint falhou: formate o arquivo"\nexit 1\n')
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(path), "config", "core.hooksPath", ".githooks"], check=True)


async def test_commit_all_raises_when_pre_commit_hook_blocks(tmp_path: Path) -> None:
    # falha silenciosa #3: hook que barra o commit NÃO pode virar "diff vazio" — levanta o motivo.
    _init_repo(tmp_path)
    _install_failing_hook(tmp_path)
    (tmp_path / "novo.txt").write_text("conteudo")
    git = SubprocessGit(str(tmp_path))
    with pytest.raises(GitError) as exc:
        await git.commit_all("feat: algo")
    assert "lint falhou" in str(exc.value)  # o motivo do hook aparece


async def test_commit_all_tolerates_nothing_to_commit(tmp_path: Path) -> None:
    # árvore limpa (nada staged) → NÃO levanta (o ciclo decide o "diff vazio")
    _init_repo(tmp_path)
    git = SubprocessGit(str(tmp_path))
    await git.commit_all("chore: nada mudou")  # não deve levantar


async def test_prepare_branch_ok_local(tmp_path: Path) -> None:
    # caminho feliz: checkout -B numa branch local funciona e NÃO levanta
    _init_repo(tmp_path)
    git = SubprocessGit(str(tmp_path))
    await git.prepare_branch("feature/x")  # não deve levantar
    branch = (await git._git_out("rev-parse", "--abbrev-ref", "HEAD")).strip()
    assert branch == "feature/x"


def _init_origin_clone(tmp_path: Path) -> Path:
    """Cria um 'origin' com a base 'develop' e clona em /work — cenário do runner."""
    origin = tmp_path / "origin"
    _init_repo(origin)
    subprocess.run(["git", "-C", str(origin), "branch", "-M", "develop"], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "t"], check=True)
    return work


def _simulate_dirty_run(work: Path) -> None:
    """Run anterior deixou no /work: 1 commit (tracked) + 1 arquivo untracked."""
    (work / "adr.md").write_text("ADR do run A")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "run A"], check=True)
    (work / "lixo.txt").write_text("stray do run A")  # untracked


async def test_reset_to_base_limpa_contaminacao_do_run_anterior(tmp_path: Path) -> None:
    # #225: run A deixou commit + untracked no /work; reset_to_base volta à base LIMPA p/ o run B
    work = _init_origin_clone(tmp_path)
    _simulate_dirty_run(work)

    git = SubprocessGit(str(work))
    await git.reset_to_base("develop")

    assert not (work / "adr.md").exists()  # tracked do run A: some no reset --hard
    assert not (work / "lixo.txt").exists()  # untracked: some no clean -fd
    assert (work / "a.txt").exists()  # base intacta


# --- liberar a branch presa por outro worktree (#455 — correct/conflict × impl em VERIFYING) -----


def test_worktree_holder_path_extrai_o_path() -> None:
    # a mensagem real do git traz o path do worktree que prende a branch — parse puro
    msg = (
        "fatal: 'roboto/run-44' is already used by worktree at "
        "'/work/.worktrees/arenavalendo/main/run-44'"
    )
    assert worktree_holder_path(msg) == "/work/.worktrees/arenavalendo/main/run-44"


def test_worktree_holder_path_none_para_outra_falha() -> None:
    # falha que NÃO é "branch presa" → None (o checkout não deve mexer em worktree algum)
    assert worktree_holder_path("fatal: not a commit 'origin/roboto/run-9'") is None
    assert worktree_holder_path("") is None


def _checkout_rc(cwd: Path, branch: str) -> subprocess.CompletedProcess[str]:
    """`git checkout -B branch origin/branch` CRU (sem o fix) — p/ provar a pré-condição."""
    return subprocess.run(
        ["git", "-C", str(cwd), "checkout", "-B", branch, f"origin/{branch}"],
        capture_output=True, text=True, check=False,
    )


def _pr_branch_held_by_worktree(tmp_path: Path, branch: str) -> tuple[Path, Path]:
    """Cenário do #455: origin com `main` + a branch do PR (`roboto/run-44`) pushada; um clone
    principal (o /work do `correct`) e um worktree SEPARADO (o do `impl` em VERIFYING) que PRENDE
    essa branch. Devolve (clone_principal, path_do_worktree_holder)."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    _init_repo(seed)
    _git(seed, "branch", "-M", "main")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-q", "origin", "main")
    # a branch do PR com 1 commit próprio (o impl já empurrou — o código está no origin)
    _git(seed, "checkout", "-qb", branch)
    (seed / "feat.txt").write_text("impl do PR")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "feat: impl")
    _git(seed, "push", "-q", "origin", branch)
    # clone principal (o /work onde o correct/conflict roda), já sabendo da branch remota
    main = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(bare), str(main)], check=True)
    _git(main, "config", "user.email", "t@t")
    _git(main, "config", "user.name", "t")
    _git(main, "fetch", "-q", "origin", branch)
    # o worktree do impl (em VERIFYING) PRENDE a branch — exatamente o que faz o git recusar
    holder = tmp_path / "holder"
    _git(main, "worktree", "add", "-q", str(holder), branch)
    return main, holder


async def test_checkout_remote_libera_branch_presa_por_outro_worktree(tmp_path: Path) -> None:
    # MUST-HAVE #455: o `correct`/`conflict` dá checkout da branch do PR que o worktree do `impl`
    # (em VERIFYING) prende → antes morria "already used by worktree"; agora LIBERA o holder pushado
    # (worktree remove --force) e segue. Prova com git de verdade (não mock).
    branch = "roboto/run-44"
    main, holder = _pr_branch_held_by_worktree(tmp_path, branch)
    # pré-condição: um checkout CRU dessa branch falha com "already used by worktree" (o que
    # derrubava o correct/conflict antes do fix)
    cru = _checkout_rc(main, branch)
    assert cru.returncode != 0
    assert worktree_holder_path(cru.stderr + cru.stdout) == str(holder)

    git = SubprocessGit(str(main))
    await git.checkout_remote(branch)  # NÃO pode levantar — libera o holder e dá o checkout

    # o correct agora está NA branch do PR, no clone principal
    assert _git(main, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert (main / "feat.txt").exists()  # estado do PR materializado (o impl do holder)
    # o holder pushado foi removido (branch liberada) — não aparece mais no `worktree list`
    lista = _git(main, "worktree", "list", "--porcelain")
    assert str(holder) not in lista


async def test_checkout_remote_nao_mexe_em_worktree_para_outra_falha(tmp_path: Path) -> None:
    # SAFETY: falha de checkout que NÃO é "branch presa" (ex.: ref inexistente) propaga GitError —
    # não tenta remover worktree nenhum (o parser devolve None → caminho de erro normal).
    _init_repo(tmp_path)
    git = SubprocessGit(str(tmp_path))
    with pytest.raises(GitError):
        await git.checkout_remote("roboto/nao-existe")


# --- resolve_base: discovery-first (override explícito > default branch descoberta > "main") ---


async def test_resolve_base_override_por_repo_vence() -> None:
    from roboto.app.git_ops import resolve_base

    async def _never() -> str:
        raise AssertionError("não deve descobrir quando há override")

    got = await resolve_base("org/be", {"org/be": "develop"}, "", _never)
    assert got == "develop"


async def test_resolve_base_global_vence_descoberta() -> None:
    from roboto.app.git_ops import resolve_base

    async def _disc() -> str:
        return "develop"

    assert await resolve_base("org/x", {}, "main", _disc) == "main"  # global explícito manda


async def test_resolve_base_descobre_quando_sem_override() -> None:
    from roboto.app.git_ops import resolve_base

    async def _disc() -> str:
        return "develop"  # default branch do repo-alvo

    assert await resolve_base("org/x", {}, "", _disc) == "develop"


async def test_resolve_base_fallback_main_se_descoberta_vazia_ou_erro() -> None:
    from roboto.app.git_ops import resolve_base

    async def _vazio() -> str:
        return ""

    async def _erro() -> str:
        raise RuntimeError("origin/HEAD indefinido")

    assert await resolve_base("org/x", {}, "", _vazio) == "main"
    assert await resolve_base("org/x", {}, "", _erro) == "main"


def test_default_branch_le_do_clone(tmp_path: Path) -> None:
    import asyncio

    # repo com default branch 'develop' + um "clone" cujo origin/HEAD aponta pra ela.
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", "-b", "develop", str(origin)], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "user.name", "t"], check=True)
    (origin / "a.txt").write_text("x")
    subprocess.run(["git", "-C", str(origin), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(origin), "commit", "-qm", "init"], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    got = asyncio.run(SubprocessGit(str(clone)).default_branch())
    assert got == "develop"
