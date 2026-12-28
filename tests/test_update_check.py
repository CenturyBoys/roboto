"""Testes do tick de update (#501, app.update_check): escolha de candidato + persistência."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from roboto.app.update_check import (
    Release,
    canal_casa,
    escolher_candidato,
    process_update_check_tick,
)
from roboto.orchestrator.store import InMemoryStore


def _release(version: str, **kw: object) -> Release:
    base: dict[str, object] = {
        "prerelease": False,
        "html_url": f"https://x/{version}",
        "image_digest": f"sha256:{version}",
        "previous": "",
        "min_compatible": "",
        "breaking": False,
        "rollback_safe": True,
        "migrations": [],
    }
    base.update(kw)
    return Release(version=version, **base)  # type: ignore[arg-type]


def _now() -> datetime:
    return datetime(2026, 12, 28, tzinfo=UTC)


def test_canal_casa() -> None:
    estavel = _release("1.0.0", prerelease=False)
    beta = _release("1.1.0", prerelease=True)
    assert canal_casa(estavel, "stable") is True
    assert canal_casa(beta, "stable") is False
    assert canal_casa(beta, "beta") is True


def test_escolhe_a_mais_nova_alcancavel() -> None:
    releases = [
        _release("0.2.0", min_compatible="0.1.0"),
        _release("0.3.0", min_compatible="0.2.0"),
    ]
    # da 0.2.0, só a 0.3.0 é alcançável (min_compatible 0.2.0 <= 0.2.0)
    escolhido = escolher_candidato(releases, "0.2.0", "stable")
    assert escolhido is not None and escolhido.version == "0.3.0"


def test_sem_candidato_quando_tudo_e_antigo() -> None:
    releases = [_release("0.1.0"), _release("0.2.0")]
    assert escolher_candidato(releases, "0.2.0", "stable") is None


def test_min_compatible_bloqueia_pulo() -> None:
    releases = [_release("0.5.0", min_compatible="0.4.0")]
    assert escolher_candidato(releases, "0.1.0", "stable") is None  # velha demais p/ pular direto


def test_filtra_por_canal() -> None:
    releases = [_release("0.2.0", prerelease=True)]  # só beta disponível
    assert escolher_candidato(releases, "0.1.0", "stable") is None
    escolhido = escolher_candidato(releases, "0.1.0", "beta")
    assert escolhido is not None and escolhido.version == "0.2.0"


@pytest.mark.asyncio
async def test_tick_persiste_proposta() -> None:
    store = InMemoryStore()
    releases = [_release("0.2.0", min_compatible="0.1.0", breaking=False, rollback_safe=True)]
    proposta = await process_update_check_tick(
        store, now=_now, versao_atual="0.1.0", canal="stable",
        releases_reader=lambda: releases,
    )
    assert proposta is not None and proposta["version"] == "0.2.0"
    gravado = json.loads((await store.get_app_config())["UPDATE_PROPOSAL"])
    assert gravado["version"] == "0.2.0"
    assert gravado["current_version"] == "0.1.0"
    assert gravado["rollback_safe"] is True


@pytest.mark.asyncio
async def test_tick_sem_candidato_limpa_proposta() -> None:
    store = InMemoryStore()
    await store.set_app_config({"UPDATE_PROPOSAL": '{"version":"9.9.9"}'}, _now())
    proposta = await process_update_check_tick(
        store, now=_now, versao_atual="0.2.0", canal="stable",
        releases_reader=lambda: [_release("0.1.0")],
    )
    assert proposta is None
    assert (await store.get_app_config())["UPDATE_PROPOSAL"] == ""


@pytest.mark.asyncio
async def test_tick_rede_ausente_e_noop() -> None:
    store = InMemoryStore()

    def _explode() -> list[Release]:
        raise ConnectionError("sem rede")

    proposta = await process_update_check_tick(
        store, now=_now, versao_atual="0.1.0", canal="stable", releases_reader=_explode,
    )
    assert proposta is None  # degrada p/ no-op, não levanta
