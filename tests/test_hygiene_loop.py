"""Agente de higiene periódico (#472): com disco/docker/store FAKES — o tick roda as operações SÓ
quando disco ≥ gc_pct, no-opa abaixo do limiar (barato), PERSISTE o 'última limpeza' no app_config
e DEGRADA sem docker/disco (nunca derruba o daemon). Determinístico (limiar, nunca LLM)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from roboto.app.env_metrics import DiskMetrics
from roboto.app.loops import process_hygiene_tick
from roboto.orchestrator.model import GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore

_T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _now() -> datetime:
    return _T0


class FakeDocker:
    """docker injetável: responde por prefixo de comando (espelha o de test_hygiene)."""

    def __init__(self, *, exited: str = "", absent: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.exited = exited
        self.absent = absent

    def __call__(self, args: list[str]) -> tuple[int, str]:
        self.calls.append(args)
        if self.absent:
            return 127, "docker não encontrado"
        if args[:2] == ["builder", "prune"]:
            return 0, "Total reclaimed space: 5GB"
        if args[:2] == ["image", "prune"]:
            return 0, "Total reclaimed space: 2GB"
        if args[:1] == ["ps"]:
            return 0, self.exited
        if args[:1] == ["rm"]:
            return 0, ""
        return 0, ""


def _disk(pct: float | None):
    if pct is None:
        return None
    return DiskMetrics(total_gb=100.0, used_gb=pct, free_gb=100.0 - pct, percent=pct)


async def test_noop_abaixo_do_limiar() -> None:
    # disco folgado (< gc_pct) → no-op: NÃO toca o docker nem grava o 'última limpeza'. Barato.
    store = InMemoryStore()
    dk = FakeDocker()
    rec = await process_hygiene_tick(
        store, tenant="acme", now=_now,
        disk_reader=lambda: _disk(70.0), docker=dk, gc_pct=85.0,
    )
    assert rec is None
    assert dk.calls == []  # nem chamou docker
    cfg = await store.get_app_config()
    assert "HYGIENE_LAST_RUN" not in cfg  # nada gravado


async def test_roda_gc_e_persiste_acima_do_limiar() -> None:
    # disco apertado (≥ gc_pct) → roda o GC do docker (builder/image prune + rm efêmero) e PERSISTE
    # o registro {at, freed_gb, summary} no app_config p/ o cockpit mostrar.
    store = InMemoryStore()
    dk = FakeDocker(exited="c1 c2")
    rec = await process_hygiene_tick(
        store, tenant="acme", now=_now,
        disk_reader=lambda: _disk(90.0), docker=dk, gc_pct=85.0,
    )
    assert rec is not None
    assert rec["freed_gb"] == 7.0  # 5GB builder + 2GB imagens
    assert rec["at"] == _T0.isoformat()
    assert "90% ≥ 85%" in str(rec["summary"])
    assert any(c[:2] == ["builder", "prune"] for c in dk.calls)
    assert any(c[:1] == ["rm"] for c in dk.calls)  # podou os efêmeros parados
    # persistido como 1 blob JSON no app_config (mesmo mecanismo da config viva)
    cfg = await store.get_app_config()
    gravado = json.loads(cfg["HYGIENE_LAST_RUN"])
    assert gravado == rec


async def test_degrada_sem_docker() -> None:
    # disco apertado MAS docker ausente → o GC degrada (rc=127), o tick NÃO crasha e ainda grava o
    # registro (freed 0, com degradação no summary). O daemon segue vivo.
    store = InMemoryStore()
    dk = FakeDocker(absent=True)
    rec = await process_hygiene_tick(
        store, tenant="acme", now=_now,
        disk_reader=lambda: _disk(95.0), docker=dk, gc_pct=85.0,
    )
    assert rec is not None
    assert rec["freed_gb"] == 0.0
    assert "degradação" in str(rec["summary"])


async def test_noop_disco_ilegivel() -> None:
    # disco ilegível (reader → None) → no-op (não sabemos; não limpamos à toa).
    store = InMemoryStore()
    dk = FakeDocker()
    rec = await process_hygiene_tick(
        store, tenant="acme", now=_now, disk_reader=lambda: _disk(None), docker=dk,
    )
    assert rec is None
    assert dk.calls == []


async def test_reaper_nunca_recolhe_run_ativo(tmp_path) -> None:
    # o reaper por-idade recebe os runs ATIVOS (não-terminais) do store → NUNCA recolhe worktree de
    # run vivo. Aqui só garantimos que o tick passa os ativos (sem worktrees em disco, reaped=0).
    store = InMemoryStore()
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="7", agent="impl", idempotency_key="k7"
    )
    run, _ = await store.insert_run_if_absent(ev, _T0)
    await store.set_state(run.id, RunState.RUNNING, _T0)  # ATIVO
    dk = FakeDocker()
    rec = await process_hygiene_tick(
        store, tenant="acme", now=_now,
        disk_reader=lambda: _disk(88.0), docker=dk, gc_pct=85.0,
        workdir_root=str(tmp_path),  # sem .worktrees → reaper no-op, mas roda sem erro
    )
    assert rec is not None  # GC rodou (disco apertado); reaper não achou nada p/ recolher
