"""Métricas de ambiente (#467): o parser vira entradas fake de df//proc/docker no snapshot; docker
ausente degrada p/ null; a rota /env devolve o shape (leitores fakes, sem I/O real)."""

from __future__ import annotations

import httpx

from roboto.app.env_metrics import (
    collect,
    parse_docker_df,
    parse_meminfo,
    read_cpu,
    read_disk,
)
from roboto.orchestrator.store import InMemoryStore
from roboto.web.console import build_console

_GiB = 1024**3
_TOKEN = "console-secret"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def test_read_disk_turns_bytes_into_gb_and_percent() -> None:
    disk = read_disk(reader=lambda _: (100 * _GiB, 92 * _GiB, 8 * _GiB))
    assert disk is not None
    assert disk.total_gb == 100.0
    assert disk.used_gb == 92.0
    assert disk.free_gb == 8.0
    assert disk.percent == 92.0  # o cenário do dono: quase cheio


def test_read_disk_degrades_to_none_on_oserror() -> None:
    def boom(_: str) -> tuple[int, int, int]:
        raise OSError("sem acesso")

    assert read_disk(reader=boom) is None


def test_read_cpu_approximates_percent_from_load_over_cores() -> None:
    cpu = read_cpu(load=lambda: (4.0, 3.0, 2.0), cores=lambda: 8)
    assert cpu.cores == 8
    assert cpu.load1 == 4.0
    assert cpu.percent == 50.0  # 4 / 8 * 100


def test_read_cpu_caps_percent_at_100_when_overloaded() -> None:
    cpu = read_cpu(load=lambda: (20.0, 1.0, 1.0), cores=lambda: 4)
    assert cpu.percent == 100.0


def test_read_cpu_degrades_each_reader_independently() -> None:
    def no_load() -> tuple[float, float, float]:
        raise OSError

    cpu = read_cpu(load=no_load, cores=lambda: 8)
    assert cpu.cores == 8
    assert cpu.load1 is None
    assert cpu.percent is None  # sem load não dá pra estimar


def test_parse_meminfo_used_is_total_minus_available() -> None:
    text = "MemTotal:       16000000 kB\nMemFree:  1000000 kB\nMemAvailable:    4000000 kB\n"
    mem = parse_meminfo(text)
    assert mem.total_gb == round(16000000 * 1024 / _GiB, 2)
    assert mem.percent == 75.0  # (16M - 4M) / 16M
    assert mem.used_gb == round(12000000 * 1024 / _GiB, 2)


def test_parse_meminfo_missing_available_leaves_used_none() -> None:
    mem = parse_meminfo("MemTotal:       16000000 kB\n")
    assert mem.total_gb is not None
    assert mem.used_gb is None
    assert mem.percent is None


def test_parse_docker_df_parses_sizes_and_sums_reclaimable() -> None:
    stdout = "\n".join(
        [
            '{"Type":"Images","Size":"2.5GB","Reclaimable":"1GB (40%)"}',
            '{"Type":"Build Cache","Size":"3GB","Reclaimable":"3GB (100%)"}',
            '{"Type":"Local Volumes","Size":"512MB","Reclaimable":"0B (0%)"}',
        ]
    )
    docker = parse_docker_df(0, stdout)
    assert docker.images_gb == 2.5
    assert docker.build_cache_gb == 3.0
    assert docker.volumes_gb == 0.51  # 512MB ≈ 0.51GB (SI)
    assert docker.reclaimable_gb == 4.0  # 1 + 3 + 0


def test_parse_docker_df_degrades_to_nulls_when_docker_absent() -> None:
    docker = parse_docker_df(127, "")
    assert docker.images_gb is None
    assert docker.build_cache_gb is None
    assert docker.volumes_gb is None
    assert docker.reclaimable_gb is None


def test_collect_assembles_snapshot_from_fake_readers() -> None:
    snap = collect(
        disk=lambda _: (100 * _GiB, 50 * _GiB, 50 * _GiB),
        load=lambda: (2.0, 1.0, 1.0),
        cores=lambda: 4,
        proc=lambda _: "MemTotal: 8000000 kB\nMemAvailable: 2000000 kB\n",
        df=lambda: (0, '{"Type":"Images","Size":"1GB","Reclaimable":"0B (0%)"}'),
    )
    data = snap.to_dict()
    assert data["disk"]["percent"] == 50.0  # type: ignore[index]
    assert data["cpu"]["percent"] == 50.0  # type: ignore[index]
    assert data["memory"]["percent"] == 75.0  # type: ignore[index]
    assert data["docker"]["images_gb"] == 1.0  # type: ignore[index]


def test_collect_docker_absent_leaves_docker_nulls_without_crashing() -> None:
    snap = collect(
        disk=lambda _: (10 * _GiB, 1 * _GiB, 9 * _GiB),
        load=lambda: (0.0, 0.0, 0.0),
        cores=lambda: 2,
        proc=lambda _: "MemTotal: 1000 kB\nMemAvailable: 500 kB\n",
        df=lambda: (127, ""),
    )
    data = snap.to_dict()
    assert data["docker"] == {
        "images_gb": None,
        "build_cache_gb": None,
        "volumes_gb": None,
        "reclaimable_gb": None,
    }


async def test_env_route_returns_shape() -> None:
    store = InMemoryStore()
    app = build_console(store, tenant="acme", token=_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as client:
        resp = await client.get("/env", headers=_AUTH)
    assert resp.status_code == 200
    body = resp.json()
    # last_gc (#472): última limpeza do agente de higiene; null quando nunca rodou (store vazio).
    # version (#501): versão corrente da instância, p/ o auto-update comparar com o canal.
    assert set(body) == {"disk", "cpu", "memory", "docker", "last_gc", "version"}
    assert body["last_gc"] is None
    assert isinstance(body["version"], str) and body["version"]
    assert set(body["cpu"]) == {"percent", "cores", "load1"}
    assert set(body["memory"]) == {"total_gb", "used_gb", "percent"}
    assert set(body["docker"]) == {
        "images_gb",
        "build_cache_gb",
        "volumes_gb",
        "reclaimable_gb",
    }


async def test_env_route_surfaces_last_gc() -> None:
    # #472: o agente de higiene persiste HYGIENE_LAST_RUN no app_config; /env o devolve em last_gc
    # p/ o Monitor mostrar a "última limpeza".
    import json
    from datetime import UTC, datetime

    store = InMemoryStore()
    rec = {"at": "2026-01-01T12:00:00+00:00", "freed_gb": 3.4, "summary": "disco a 90% ≥ 85%"}
    await store.set_app_config(
        {"HYGIENE_LAST_RUN": json.dumps(rec)}, datetime(2026, 1, 1, tzinfo=UTC)
    )
    app = build_console(store, tenant="acme", token=_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as client:
        resp = await client.get("/env", headers=_AUTH)
    assert resp.status_code == 200
    assert resp.json()["last_gc"] == rec


async def test_env_route_requires_auth() -> None:
    store = InMemoryStore()
    app = build_console(store, tenant="acme", token=_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as client:
        resp = await client.get("/env")
    assert resp.status_code == 401
