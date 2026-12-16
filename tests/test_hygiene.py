"""Higiene de ambiente (#469/#470/#471): com docker/disco/relógio FAKES — gc_docker emite as podas
certas e NUNCA uma poda que atinja volume da allowlist; is_protected casa os sufixos duráveis e
rejeita roboto-run; disk_guard roda GC ≥ gc_pct e FALHA ≥ abort_pct após o GC; reap_worktrees pula
ativos/jovens e remove velhos sem uso; docker ausente degrada sem crashar."""

from __future__ import annotations

import os

from roboto.app.env_metrics import DiskMetrics
from roboto.app.hygiene import (
    CleanupReport,
    disk_guard,
    gc_docker,
    guard_disk_precheck,
    is_protected,
    reap_worktrees,
)


class FakeDocker:
    """docker injetável: grava os args chamados e responde por prefixo de comando."""

    def __init__(
        self,
        *,
        exited_containers: str = "",
        absent: bool = False,
        builder_reclaimed: str = "5GB",
        image_reclaimed: str = "2GB",
    ) -> None:
        self.calls: list[list[str]] = []
        self.exited = exited_containers
        self.absent = absent
        self.builder_reclaimed = builder_reclaimed
        self.image_reclaimed = image_reclaimed

    def __call__(self, args: list[str]) -> tuple[int, str]:
        self.calls.append(args)
        if self.absent:
            return 127, "docker não encontrado"
        if args[:2] == ["builder", "prune"]:
            return 0, f"Total reclaimed space: {self.builder_reclaimed}"
        if args[:2] == ["image", "prune"]:
            return 0, f"Total reclaimed space: {self.image_reclaimed}"
        if args[:1] == ["ps"]:
            return 0, self.exited
        if args[:1] == ["rm"]:
            return 0, ""
        return 0, ""


def _disk(pct: float) -> DiskMetrics:
    return DiskMetrics(total_gb=100.0, used_gb=pct, free_gb=100.0 - pct, percent=pct)


# ---- is_protected (allowlist — testar duro) --------------------------------------------------


def test_is_protected_matches_durable_suffixes() -> None:
    for nome in (
        "roboto_work",
        "fleet_pgdata",
        "proj_bot_claude",
        "x_engine_conv",
        "cockpit_vscode",
    ):
        assert is_protected(nome), nome


def test_is_protected_rejects_ephemeral_roboto_run() -> None:
    for nome in (
        "roboto-run123-postgres",
        "roboto-run9-redis",
        "some-dangling-vol",
        "",
        "   ",
    ):
        assert not is_protected(nome), nome


# ---- gc_docker -------------------------------------------------------------------------------


def test_gc_docker_issues_the_right_prunes_and_sums_freed() -> None:
    docker = FakeDocker(exited_containers="c1\nc2\n")
    rep = gc_docker(docker, cache_cap_gb=20.0)
    cmds = [c[:2] for c in docker.calls]
    assert ["builder", "prune"] in cmds
    assert ["image", "prune"] in cmds
    # build cache podado com teto (--keep-storage), não zerado
    builder = next(c for c in docker.calls if c[:2] == ["builder", "prune"])
    assert any(a.startswith("--keep-storage=") for a in builder)
    # efêmeros parados removidos com `rm -fv` (volume anônimo junto), por id
    rm_calls = [c for c in docker.calls if c[:1] == ["rm"]]
    assert rm_calls == [["rm", "-fv", "c1", "c2"]]
    assert rep.removed["ephemeral_containers"] == ["c1", "c2"]
    assert rep.freed_gb == 7.0  # 5GB (builder) + 2GB (images)


def test_gc_docker_removes_ephemeral_containers_with_volume_flag() -> None:
    """Containers efêmeros PARADOS saem com ``rm -fv`` — o ``-v`` leva o volume ANÔNIMO junto (cura
    na fonte do acúmulo de 522 órfãos) SEM varrer a máquina."""
    docker = FakeDocker(exited_containers="c1\n")
    gc_docker(docker)
    rm_calls = [c for c in docker.calls if c[:1] == ["rm"]]
    assert rm_calls == [["rm", "-fv", "c1"]]


def test_gc_docker_never_scans_or_removes_any_volume() -> None:
    """SEGURANÇA (máquina compartilhada): gc_docker NUNCA varre dangling (``volume ls``) nem remove
    volume por id/prune — isso apagava volume de OUTRO projeto. O volume anônimo sai só via o ``-v``
    do container efêmero DO FLEET; nunca se toca em volume de terceiro (``infra_viewer-pg`` etc)."""
    docker = FakeDocker(exited_containers="c1\n")
    gc_docker(docker)
    cmds = [c[:2] for c in docker.calls]
    assert ["volume", "ls"] not in cmds  # não varre dangling
    assert ["volume", "rm"] not in cmds  # não remove volume por id
    assert ["volume", "prune"] not in cmds  # nem prune cego
    # nenhum `rm` nominal de um volume de terceiro: o único rm é o do container efêmero por id
    rm_targets = [a for c in docker.calls if c[:1] == ["rm"] for a in c[2:]]
    for terceiro in ("infra_viewer-pg", "poc_claude_sessions", "poc_target_repo"):
        assert terceiro not in rm_targets


def test_gc_docker_degrades_when_docker_absent() -> None:
    docker = FakeDocker(absent=True)
    rep = gc_docker(docker)
    assert rep.total_removed() == 0
    assert rep.freed_gb == 0.0
    assert any("docker ausente" in e for e in rep.errors)


# ---- disk_guard ------------------------------------------------------------------------------


def test_disk_guard_folgado_nem_roda_gc() -> None:
    docker = FakeDocker()
    res = disk_guard(lambda: _disk(50.0), docker, gc_pct=85.0, abort_pct=92.0)
    assert res.ok
    assert res.disk_pct == 50.0
    assert docker.calls == []  # disco folgado → não tocou o docker


def test_disk_guard_roda_gc_acima_do_gc_pct_e_libera() -> None:
    docker = FakeDocker()
    leituras = iter([_disk(88.0), _disk(70.0)])  # antes alto, depois do GC baixou
    res = disk_guard(lambda: next(leituras), docker, gc_pct=85.0, abort_pct=92.0)
    assert res.ok
    assert res.disk_pct == 70.0
    assert res.report is not None
    assert ["builder", "prune"] in [c[:2] for c in docker.calls]


def test_disk_guard_falha_acima_do_abort_pct_apos_gc() -> None:
    docker = FakeDocker()
    leituras = iter([_disk(95.0), _disk(94.0)])  # GC não resolveu
    res = disk_guard(lambda: next(leituras), docker, gc_pct=85.0, abort_pct=92.0)
    assert not res.ok
    assert res.disk_pct == 94.0
    assert "⚠️" in res.reason
    assert "94" in res.reason  # a % aparece no motivo p/ o feed
    assert res.report is not None


def test_disk_guard_disco_ilegivel_degrada_ok() -> None:
    docker = FakeDocker()
    res = disk_guard(lambda: None, docker, gc_pct=85.0, abort_pct=92.0)
    assert res.ok  # sem leitura → não bloqueia a CI
    assert res.disk_pct is None
    assert docker.calls == []


def test_guard_disk_precheck_usa_leitor_injetado() -> None:
    docker = FakeDocker()
    res = guard_disk_precheck(docker, disk_reader=lambda: _disk(10.0))
    assert res.ok
    assert res.disk_pct == 10.0


# ---- reap_worktrees --------------------------------------------------------------------------


def _mk_worktree(root: str, repo: str, run_id: int, *, age_days: float, now: float) -> str:
    path = os.path.join(root, ".worktrees", repo, f"run-{run_id}")
    os.makedirs(path, exist_ok=True)
    mtime = now - age_days * 86400.0
    os.utime(path, (mtime, mtime))
    return path


def test_reap_worktrees_removes_old_unused_spares_young_and_active(tmp_path: object) -> None:
    root = str(tmp_path)
    now = 1_000_000_000.0
    velho = _mk_worktree(root, "org/repo", 1, age_days=30.0, now=now)
    jovem = _mk_worktree(root, "org/repo", 2, age_days=1.0, now=now)
    velho_ativo = _mk_worktree(root, "org/repo", 3, age_days=30.0, now=now)
    # clone principal e um dir não-run jamais entram
    os.makedirs(os.path.join(root, ".worktrees", "org/repo", "not-a-run"), exist_ok=True)

    rep = reap_worktrees(
        root, max_age_days=7, now=lambda: now, active_run_ids={3},
    )
    assert rep.removed.get("old_worktrees") == [velho]
    assert not os.path.isdir(velho)
    assert os.path.isdir(jovem)  # jovem preservado
    assert os.path.isdir(velho_ativo)  # ativo preservado mesmo velho
    assert any("jovem" in s for s in rep.skipped)
    assert any("run ativo" in s for s in rep.skipped)


def test_reap_worktrees_missing_root_is_noop() -> None:
    rep = reap_worktrees("/nao/existe/mesmo", max_age_days=7, now=lambda: 0.0)
    assert isinstance(rep, CleanupReport)
    assert rep.total_removed() == 0
    assert rep.errors == []


def test_reap_worktrees_ignores_non_run_dirs(tmp_path: object) -> None:
    root = str(tmp_path)
    now = 1_000_000_000.0
    base = os.path.join(root, ".worktrees", "org/repo")
    os.makedirs(os.path.join(base, "run-abc"), exist_ok=True)  # não-numérico
    os.makedirs(os.path.join(base, "trash"), exist_ok=True)
    mtime = now - 100 * 86400.0
    os.utime(os.path.join(base, "run-abc"), (mtime, mtime))
    rep = reap_worktrees(root, max_age_days=7, now=lambda: now)
    assert rep.total_removed() == 0  # nenhum run-<digits> → nada a reapar
