"""Provisionamento do /work (clone dos repos-alvo) — partes puras, sem git/rede."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from roboto.app.workspace import (
    _node_install_cmd,
    _redact,
    clone_url,
    ensure_repo_cloned,
    ensure_run_worktree,
    list_orphan_clones,
    list_run_worktrees,
    orphan_clones_to_remove,
    reconcile_clones,
    reconcile_worktrees,
    remove_orphan_clone,
    remove_run_worktree,
    run_worktree_path,
    worktrees_to_reap,
)
from roboto.result import Ok


def test_clone_url_embute_token_x_access() -> None:
    url = clone_url("arenavalendo/main", "ghp_SEGREDO")
    assert url == "https://x-access-token:ghp_SEGREDO@github.com/arenavalendo/main.git"


def test_clone_url_github_default_byte_identico() -> None:
    # INVARIANTE Q2: forge/host default = string EXATA de hoje (byte-idêntico)
    assert clone_url("org/app", "tok") == "https://x-access-token:tok@github.com/org/app.git"


def test_clone_url_gitlab_usa_oauth2() -> None:
    # PAT do GitLab sobre https → userinfo oauth2:<token>
    url = clone_url("grp/app", "tok", forge="gitlab")
    assert url == "https://oauth2:tok@gitlab.com/grp/app.git"


def test_clone_url_github_host_override_enterprise() -> None:
    # self-hosted/Enterprise (GHE): host sobrescreve github.com
    url = clone_url("org/app", "tok", forge="github", host="ghe.acme.com")
    assert url == "https://x-access-token:tok@ghe.acme.com/org/app.git"


def test_clone_url_forge_desconhecido_erra() -> None:
    with pytest.raises(ValueError, match="github, gitlab"):
        clone_url("org/app", "tok", forge="bitbucket")


def test_redact_remove_o_token() -> None:
    raw = "fatal: unable to access 'https://x-access-token:ghp_SEGREDO@github.com/...'"
    out = _redact(raw, "ghp_SEGREDO")
    assert "ghp_SEGREDO" not in out
    assert "***" in out


async def test_ja_clonado_e_noop(tmp_path: object) -> None:
    # cria <root>/owner/repo/.git → ensure deve devolver Ok sem clonar (idempotente)
    root = str(tmp_path)
    dest = os.path.join(root, "owner", "repo", ".git")
    os.makedirs(dest)
    res = await ensure_repo_cloned("owner/repo", token="t", workdir_root=root)
    assert isinstance(res, Ok)
    assert res.value.endswith("owner/repo")


async def test_sem_token_falha_claro(tmp_path: object) -> None:
    res = await ensure_repo_cloned("owner/repo", token="", workdir_root=str(tmp_path))
    assert not isinstance(res, Ok)
    assert "GITHUB_API_TOKEN" in res.error.message


# --- worktree isolado por-run (anti-contenção) — integração com git real -------------------------

def test_node_install_cmd_por_lockfile(tmp_path: object) -> None:
    # o install do worktree é escolhido pelo lockfile presente (pnpm > npm > yarn); vazio = sem deps
    root = str(tmp_path)
    assert _node_install_cmd(root) == ()  # sem lockfile → nada a instalar
    open(os.path.join(root, "pnpm-lock.yaml"), "w").close()
    assert _node_install_cmd(root) == ("pnpm", "install", "--frozen-lockfile", "--prefer-offline")


def test_node_install_cmd_npm_e_yarn(tmp_path: object) -> None:
    import os as _os

    npm = str(tmp_path / "npm")
    yarn = str(tmp_path / "yarn")
    _os.makedirs(npm)
    _os.makedirs(yarn)
    open(os.path.join(npm, "package-lock.json"), "w").close()
    open(os.path.join(yarn, "yarn.lock"), "w").close()
    assert _node_install_cmd(npm) == ("npm", "ci", "--prefer-offline", "--no-audit")
    assert _node_install_cmd(yarn) == ("yarn", "install", "--frozen-lockfile")


def test_run_worktree_path_fora_do_clone_principal() -> None:
    p = run_worktree_path("owner/repo", 7, workdir_root="/work")
    assert p == "/work/.worktrees/owner/repo/run-7"
    # NÃO é subdir do clone principal /work/owner/repo (senão colidiria com ele)
    assert not p.startswith("/work/owner/repo/")


def _git(cwd: str, *args: str) -> None:
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True)


def _current_branch(cwd: str) -> str:
    out = subprocess.run(
        ["git", "-C", cwd, "branch", "--show-current"], capture_output=True, text=True
    )
    return out.stdout.strip()


def _write(path: str, content: str) -> None:
    with open(path, "w") as f:
        f.write(content)


def _exists(path: str) -> bool:
    return os.path.exists(path)


def _isdir(path: str) -> bool:
    return os.path.isdir(path)


def _mk_remote_and_clone(root: str, repo: str) -> str:
    """Cria um 'remote' bare local com um commit em `main` e clona em {root}/{repo} (origin → bare).
    Devolve o path do clone principal. Evita rede/GitHub — exercita o worktree de verdade."""
    bare = os.path.join(root, "remote.git")
    seed = os.path.join(root, "seed")
    subprocess.run(["git", "init", "--bare", "-b", "main", bare], check=True, capture_output=True)
    os.makedirs(seed)
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "t@t")
    _git(seed, "config", "user.name", "t")
    with open(os.path.join(seed, "README.md"), "w") as f:
        f.write("hello\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "init")
    _git(seed, "remote", "add", "origin", bare)
    _git(seed, "push", "origin", "main")
    main = os.path.join(root, repo)
    os.makedirs(os.path.dirname(main))
    subprocess.run(["git", "clone", bare, main], check=True, capture_output=True)
    return main


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
async def test_worktrees_isolam_runs_concorrentes(tmp_path: object) -> None:
    root = str(tmp_path)
    repo = "owner/app"
    _mk_remote_and_clone(root, repo)
    # dois runs → dois worktrees SEPARADOS, cada um na sua branch roboto/run-N
    wt1 = await ensure_run_worktree(repo, 1, base="main", token="", workdir_root=root)
    wt2 = await ensure_run_worktree(repo, 2, base="main", token="", workdir_root=root)
    assert isinstance(wt1, Ok) and isinstance(wt2, Ok)
    assert wt1.value != wt2.value  # diretórios distintos → sem contenção
    assert _exists(os.path.join(wt1.value, "README.md"))  # árvore da base materializada
    assert _current_branch(wt1.value) == "roboto/run-1"
    # editar no wt1 NÃO aparece no wt2 (isolamento real da árvore de trabalho)
    _write(os.path.join(wt1.value, "novo.txt"), "x")
    assert not _exists(os.path.join(wt2.value, "novo.txt"))
    # remove limpa o diretório + metadados
    await remove_run_worktree(repo, 1, workdir_root=root)
    assert not _isdir(wt1.value)


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
async def test_ensure_worktree_idempotente_mesmo_id(tmp_path: object) -> None:
    root = str(tmp_path)
    repo = "owner/app"
    _mk_remote_and_clone(root, repo)
    wt_a = await ensure_run_worktree(repo, 5, base="main", token="", workdir_root=root)
    # recriar o MESMO id não explode (remove o velho antes) — cobre retry do run
    wt_b = await ensure_run_worktree(repo, 5, base="main", token="", workdir_root=root)
    assert isinstance(wt_a, Ok) and isinstance(wt_b, Ok)
    assert wt_a.value == wt_b.value and _isdir(wt_b.value)


# --- reaper de worktree órfão (#368) ------------------------------------------------------------


def test_worktrees_to_reap_recolhe_so_os_nao_ativos() -> None:
    # decisão pura: existem worktrees 1,2,3,4; ativos (não-terminal no DB) = {2,4} → recolhe 1 e 3
    assert worktrees_to_reap([1, 2, 3, 4], {2, 4}) == [1, 3]
    assert worktrees_to_reap([5], {5}) == []          # ativo → mantém
    assert worktrees_to_reap([7], set()) == [7]       # ausente do DB → órfão
    assert worktrees_to_reap([], {1, 2}) == []        # nada pra recolher


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
async def test_reconcile_recolhe_orfaos_e_preserva_ativo(tmp_path: object) -> None:
    root = str(tmp_path)
    repo = "owner/app"
    _mk_remote_and_clone(root, repo)
    for rid in (1, 2, 3):
        assert isinstance(
            await ensure_run_worktree(repo, rid, base="main", token="", workdir_root=root), Ok
        )
    assert sorted(await list_run_worktrees(repo, workdir_root=root)) == [1, 2, 3]
    # só o run 2 está ativo no DB → recolhe 1 e 3, preserva 2 (libera as branches roboto/run-1,3)
    reaped = await reconcile_worktrees(repo, {2}, workdir_root=root)
    assert reaped == [1, 3]
    assert await list_run_worktrees(repo, workdir_root=root) == [2]
    assert not _isdir(run_worktree_path(repo, 1, workdir_root=root))
    assert _isdir(run_worktree_path(repo, 2, workdir_root=root))


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
async def test_list_e_remove_pegam_dir_orfao_desregistrado(tmp_path: object) -> None:
    # modo B: um worktree DESregistrado do git (ex.: branch deletada no merge) some do
    # `worktree list` mas o DIR fica — invisível ao reaper por-registro e prende o checkout.
    # list_run_worktrees varre o disco (acha o órfão) e remove_run_worktree apaga o dir na marra.
    root = str(tmp_path)
    repo = "owner/app"
    _mk_remote_and_clone(root, repo)
    orfao = run_worktree_path(repo, 42, workdir_root=root)
    os.makedirs(orfao)  # dir órfão, SEM registro no git
    _write(os.path.join(orfao, "resto.txt"), "x")
    assert 42 in await list_run_worktrees(repo, workdir_root=root)  # achou pela varredura de disco
    await remove_run_worktree(repo, 42, workdir_root=root)
    assert not _isdir(orfao)  # apagou o dir desregistrado
    assert 42 not in await list_run_worktrees(repo, workdir_root=root)


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
async def test_watchdog_reapa_worktree_do_zumbi(tmp_path: object) -> None:
    # o watchdog mata o run zumbi E remove o worktree NA HORA (senão o `correct` colide no checkout
    # de roboto/run-<id> antes dos 300s do reaper — foi o run 316/pr 580).
    from datetime import UTC, datetime, timedelta

    from roboto.app.loops import process_stall_watchdog
    from roboto.orchestrator.model import GithubEvent, RunState
    from roboto.orchestrator.store import InMemoryStore

    root = str(tmp_path)
    repo = "owner/app"
    _mk_remote_and_clone(root, repo)
    store = InMemoryStore()
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    ev = GithubEvent(tenant="acme", repo=repo, issue_id="7", agent="impl", idempotency_key="k")
    run, _ = await store.insert_run_if_absent(ev, t0)
    await store.set_state(run.id, RunState.RUNNING, t0)
    wt = await ensure_run_worktree(repo, run.id, base="main", token="", workdir_root=root)
    assert isinstance(wt, Ok) and _isdir(wt.value)

    mortos = await process_stall_watchdog(
        store, tenant="acme", now=t0 + timedelta(seconds=1200), zombie_timeout_s=900.0,
        is_live=lambda _rid: False, workdir_root=root,
    )
    assert mortos == [run.id]
    assert not _isdir(wt.value)  # worktree removido NA HORA (branch liberada p/ o correct)


# --- reaper de clone principal órfão (#471) -------------------------------------------------------


def _cria_clone_falso(root: str, repo: str) -> str:
    """Cria um clone simulado em ``{root}/{repo}`` (cria o ``.git`` sem git real) — suficiente
    para ``_is_cloned`` retornar True sem executar git de verdade."""
    dest = os.path.join(root, repo)
    os.makedirs(os.path.join(dest, ".git"), exist_ok=True)
    return dest


def test_orphan_clones_to_remove_so_orfaos_sem_run_ativo() -> None:
    # (a) clone sem run ativo é candidato à remoção
    assert orphan_clones_to_remove(["org/antigo", "org/removido"], {"org/ativo"}) == [
        "org/antigo",
        "org/removido",
    ]
    # (b) clone COM run ativo nunca deve ser removido (guard determinístico)
    assert orphan_clones_to_remove(["org/antigo"], {"org/antigo"}) == []
    # (c) repo ainda em config.repos não chega aqui como órfão, mas se chegar o guard bloqueia
    assert orphan_clones_to_remove([], {"org/qualquer"}) == []


async def test_list_orphan_clones_ignora_repos_ativos(tmp_path: object) -> None:
    root = str(tmp_path)
    _cria_clone_falso(root, "org/ativo")
    _cria_clone_falso(root, "org/orfao")
    # apenas org/orfao deve aparecer; org/ativo está em active_repos
    orphans = await list_orphan_clones({"org/ativo"}, workdir_root=root)
    assert orphans == ["org/orfao"]


async def test_list_orphan_clones_ignora_worktrees_dir(tmp_path: object) -> None:
    root = str(tmp_path)
    # o diretório .worktrees NÃO deve ser varredado (começa com ".")
    wt = os.path.join(root, ".worktrees", "org", "repo")
    os.makedirs(os.path.join(wt, ".git"), exist_ok=True)
    orphans = await list_orphan_clones(set(), workdir_root=root)
    assert orphans == []


async def test_list_orphan_clones_sem_git_nao_retorna(tmp_path: object) -> None:
    root = str(tmp_path)
    # diretório sem .git (ex.: artefato solto) não é clone → não retorna
    os.makedirs(os.path.join(root, "org", "nao-clone"), exist_ok=True)
    orphans = await list_orphan_clones(set(), workdir_root=root)
    assert orphans == []


async def test_list_orphan_clones_disco_ilegivel_retorna_parcial(tmp_path: object) -> None:
    # best-effort: disco com erro → retorna lista parcial sem explodir
    orphans = await list_orphan_clones(set(), workdir_root="/caminho/inexistente/xyz")
    assert orphans == []


async def test_remove_orphan_clone_idempotente(tmp_path: object) -> None:
    # (d) chamada em diretório já removido é no-op (sem erro)
    await remove_orphan_clone("org/inexistente", workdir_root=str(tmp_path))


async def test_remove_orphan_clone_apaga_clone_e_worktrees(tmp_path: object) -> None:
    # (e) worktrees do repo removido são limpos antes do clone
    root = str(tmp_path)
    clone_dir = _cria_clone_falso(root, "org/repo")
    # simula worktrees físicos (sem git real — suficiente para verificar a remoção do dir)
    wt_dir = os.path.join(root, ".worktrees", "org", "repo", "run-1")
    os.makedirs(wt_dir, exist_ok=True)

    await remove_orphan_clone("org/repo", workdir_root=root)

    assert not _isdir(clone_dir)
    assert not _isdir(wt_dir)
    assert not _isdir(os.path.join(root, ".worktrees", "org", "repo"))


async def test_remove_orphan_clone_worktrees_falham_mas_clone_e_removido(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    # falha ao remover .worktrees/{repo}/ não impede remoção do clone principal (best-effort)
    root = str(tmp_path)
    clone_dir = _cria_clone_falso(root, "org/repo")
    wt_base = os.path.join(root, ".worktrees", "org", "repo")
    os.makedirs(wt_base, exist_ok=True)

    _original_rmtree = shutil.rmtree

    def _rmtree_falha_no_wt(path: str, *args: object, **kwargs: object) -> None:
        if path == wt_base:
            raise OSError("permissão negada (simulado)")
        _original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _rmtree_falha_no_wt)

    # não deve lançar exceção — best-effort
    await remove_orphan_clone("org/repo", workdir_root=root)

    # o clone principal deve ter sido removido mesmo após a falha nos worktrees
    assert not _isdir(clone_dir)
    # .worktrees ainda existe (a remoção falhou, mas não impediu o clone)
    assert _isdir(wt_base)


async def test_reconcile_clones_remove_orfao_sem_run_ativo(tmp_path: object) -> None:
    # (a) clone sem run ativo é removido
    root = str(tmp_path)
    _cria_clone_falso(root, "org/antigo")
    removed = await reconcile_clones(set(), set(), workdir_root=root)
    assert removed == ["org/antigo"]
    assert not _isdir(os.path.join(root, "org", "antigo"))


async def test_reconcile_clones_preserva_clone_com_run_ativo(tmp_path: object) -> None:
    # (b) clone COM run ativo nunca é removido, mesmo fora de config.repos
    root = str(tmp_path)
    _cria_clone_falso(root, "org/em-voo")
    removed = await reconcile_clones(set(), {"org/em-voo"}, workdir_root=root)
    assert removed == []
    assert _isdir(os.path.join(root, "org", "em-voo"))


async def test_reconcile_clones_preserva_repo_ativo_em_config(tmp_path: object) -> None:
    # (c) repo ainda em config.repos não é removido
    root = str(tmp_path)
    _cria_clone_falso(root, "org/ativo")
    removed = await reconcile_clones({"org/ativo"}, set(), workdir_root=root)
    assert removed == []
    assert _isdir(os.path.join(root, "org", "ativo"))


async def test_process_clone_reaper_integrado(tmp_path: object) -> None:
    """process_clone_reaper remove clone órfão e preserva o que tem run ativo."""
    from roboto.app.loops import process_clone_reaper
    from roboto.orchestrator.model import GithubEvent, RunState
    from roboto.orchestrator.store import InMemoryStore

    root = str(tmp_path)
    _cria_clone_falso(root, "org/orfao")
    _cria_clone_falso(root, "org/em-voo")

    store = InMemoryStore()
    from datetime import UTC, datetime

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    ev = GithubEvent(
        tenant="acme", repo="org/em-voo", issue_id="1", agent="impl", idempotency_key="k"
    )
    run, _ = await store.insert_run_if_absent(ev, t0)
    # run entra como RUNNING (não-terminal) → bloqueia remoção de org/em-voo
    await store.set_state(run.id, RunState.RUNNING, t0)

    removidos = await process_clone_reaper(
        store, tenant="acme", repos=[], workdir_root=root
    )

    # org/orfao foi removido; org/em-voo preservado (run ativo)
    assert removidos == ["org/orfao"]
    assert not _isdir(os.path.join(root, "org", "orfao"))
    assert _isdir(os.path.join(root, "org", "em-voo"))
