"""Testes do updater-sidecar (#502, app.updater): decisão de drenar/lançar (docker injetável)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from roboto.app.updater import comando_sidecar, process_update_apply_tick
from roboto.orchestrator.model import GithubEvent
from roboto.orchestrator.store import InMemoryStore

_T0 = datetime(2026, 12, 28, tzinfo=UTC)


def _now() -> datetime:
    return _T0


class _Docker:
    """Fake do docker: registra o argv e devolve (code, out) configurável."""

    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> tuple[int, str]:
        self.calls.append(args)
        return self.code, "ok"


async def _aprovar(store: InMemoryStore, **extra: object) -> None:
    registro = {"version": "0.2.0", "image_digest": "sha256:abc", "rollback_safe": True, **extra}
    await store.set_app_config({"UPDATE_APPROVED": json.dumps(registro)}, _T0)


async def _run_ativo(store: InMemoryStore) -> None:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="7", agent="impl", idempotency_key="k"
    )
    await store.insert_run_if_absent(ev, _T0)


async def _tick(store: InMemoryStore, docker: _Docker, **over: str) -> dict[str, object] | None:
    kwargs: dict[str, str] = {
        "current_digest": "sha256:old",
        "image_repo": "ghcr.io/centuryboys/roboto",
        "container_name": "roboto-app",
        "compose_project": "roboto",
        "health_url": "http://localhost:8080/healthz",
    }
    kwargs.update(over)
    return await process_update_apply_tick(
        store, tenant="acme", now=_now, docker=docker, **kwargs
    )


def test_comando_sidecar_monta_docker_run() -> None:
    cmd = comando_sidecar(
        image_repo="ghcr.io/x/roboto", target_digest="sha256:t", previous_digest="sha256:p",
        container_name="roboto-app", compose_project="roboto",
        health_url="http://localhost:8080/healthz", rollback_safe=True,
    )
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in cmd
    assert "ghcr.io/x/roboto@sha256:t" in cmd  # imagem do sidecar = o digest ALVO
    assert "ROBOTO_SWAP_ROLLBACK_SAFE=1" in cmd


async def test_sem_aprovacao_e_noop() -> None:
    store = InMemoryStore()
    docker = _Docker()
    assert await _tick(store, docker) is None
    assert docker.calls == []


async def test_drena_quando_ha_run_ativo() -> None:
    store = InMemoryStore()
    await _aprovar(store)
    await _run_ativo(store)
    docker = _Docker()
    res = await _tick(store, docker)
    assert res is not None and res["state"] == "draining"
    assert docker.calls == []  # NÃO troca com run ativo


async def test_lanca_sidecar_quando_drenado() -> None:
    store = InMemoryStore()
    await _aprovar(store)
    docker = _Docker(code=0)
    res = await _tick(store, docker)
    assert res is not None and res["state"] == "swapping"
    assert len(docker.calls) == 1
    assert "ghcr.io/centuryboys/roboto@sha256:abc" in docker.calls[0]
    status = json.loads((await store.get_app_config())["UPDATE_STATUS"])
    assert status["state"] == "swapping" and status["version"] == "0.2.0"


async def test_config_de_deploy_faltando_bloqueia() -> None:
    store = InMemoryStore()
    await _aprovar(store)
    docker = _Docker()
    res = await _tick(store, docker, container_name="")  # falta config de deploy
    assert res is not None and res["state"] == "blocked"
    assert docker.calls == []  # não lança sidecar quebrado


async def test_idempotente_nao_relanca_se_swapping() -> None:
    store = InMemoryStore()
    await _aprovar(store)
    await store.set_app_config({"UPDATE_STATUS": json.dumps({"state": "swapping"})}, _T0)
    docker = _Docker()
    assert await _tick(store, docker) is None
    assert docker.calls == []
