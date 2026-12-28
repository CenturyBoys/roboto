"""Verificação de update (ADR-0002, item 5): detecta release nova no canal e PROPÕE no cockpit.

NUNCA aplica — só persiste ``UPDATE_PROPOSAL`` no app_config p/ o humano aprovar (o swap é a #502).
Determinístico; o leitor de releases é injetável (testável sem rede). Rede/credencial ausente
degrada para no-op, nunca derruba o daemon.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from roboto.orchestrator.store import Store

log = logging.getLogger(__name__)

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class Release:
    """Uma release publicada + os campos do release-manifest.yml (ADR-0002, item 4)."""

    version: str
    prerelease: bool
    html_url: str
    image_digest: str
    previous: str
    min_compatible: str
    breaking: bool
    rollback_safe: bool
    migrations: list[str]


def _tupla(versao: str) -> tuple[int, int, int] | None:
    casado = _SEMVER.match(versao.strip())
    return None if casado is None else (
        int(casado.group(1)), int(casado.group(2)), int(casado.group(3))
    )


def canal_casa(release: Release, canal: str) -> bool:
    """``stable`` = release estável (não-prerelease); ``beta``/``dogfood`` = prerelease."""
    return (not release.prerelease) if canal == "stable" else release.prerelease


def escolher_candidato(
    releases: list[Release], versao_atual: str, canal: str
) -> Release | None:
    """O candidato = a release ALCANÇÁVEL mais nova do canal. Alcançável = versão > atual E
    ``min_compatible`` <= atual (a instância pode pular direto). Sem candidato → ``None``."""
    atual = _tupla(versao_atual)
    if atual is None:
        return None
    elegiveis: list[tuple[tuple[int, int, int], Release]] = []
    for release in releases:
        versao = _tupla(release.version)
        if versao is None or not canal_casa(release, canal) or versao <= atual:
            continue
        minima = _tupla(release.min_compatible) if release.min_compatible else None
        if minima is not None and atual < minima:
            continue  # instância velha demais p/ pular direto nesta release
        elegiveis.append((versao, release))
    if not elegiveis:
        return None
    return max(elegiveis, key=lambda par: par[0])[1]


async def process_update_check_tick(
    store: Store,
    *,
    now: Callable[[], datetime],
    versao_atual: str,
    canal: str,
    releases_reader: Callable[[], list[Release]],
) -> dict[str, object] | None:
    """Lê as releases do canal, escolhe o candidato alcançável mais novo e PERSISTE a proposta
    (``UPDATE_PROPOSAL``) p/ o humano aprovar. Sem candidato → limpa a proposta. Nunca aplica."""
    try:
        releases = releases_reader()
    except Exception as exc:  # rede/credencial ausente → no-op, nunca derruba o daemon
        log.warning("update-check: leitura de releases falhou (%s) — pulo", type(exc).__name__)
        return None
    candidato = escolher_candidato(releases, versao_atual, canal)
    if candidato is None:
        await store.set_app_config({"UPDATE_PROPOSAL": ""}, now())  # nada novo → sem proposta
        return None
    proposta: dict[str, object] = {
        "at": now().isoformat(),
        "current_version": versao_atual,
        "channel": canal,
        **asdict(candidato),
    }
    await store.set_app_config({"UPDATE_PROPOSAL": json.dumps(proposta)}, now())
    log.info("update-check: proposta v%s (de v%s)", candidato.version, versao_atual)
    return proposta


def _para_release(item: dict[str, Any], manifesto: dict[str, Any] | None) -> Release:
    tag = str(item.get("tag_name", "")).lstrip("v")
    dados = manifesto or {}
    return Release(
        version=str(dados.get("version") or tag),
        prerelease=bool(item.get("prerelease", False)),
        html_url=str(item.get("html_url", "")),
        image_digest=str(dados.get("image_digest", "")),
        previous=str(dados.get("previous", "")),
        min_compatible=str(dados.get("min_compatible", "")),
        breaking=bool(dados.get("breaking", False)),
        rollback_safe=bool(dados.get("rollback_safe", True)),
        migrations=list(dados.get("migrations", []) or []),
    )


def fetch_releases(repo: str, token: str) -> list[Release]:
    """Leitor default (produção): GET das releases do ``repo`` + baixa o release-manifest.yml de
    cada uma (asset). Usado pelo tick quando nenhum leitor é injetado. NÃO é unit-testado (rede)."""
    import httpx
    import yaml

    cabecalhos = {"Accept": "application/vnd.github+json"}
    if token:
        cabecalhos["Authorization"] = f"Bearer {token}"
    with httpx.Client(timeout=15.0) as cliente:
        resposta = cliente.get(f"https://api.github.com/repos/{repo}/releases", headers=cabecalhos)
        resposta.raise_for_status()
        releases: list[Release] = []
        for item in resposta.json():
            manifesto: dict[str, Any] | None = None
            for asset in item.get("assets", []):
                if asset.get("name") == "release-manifest.yml":
                    baixa = cliente.get(
                        asset["url"],
                        headers={**cabecalhos, "Accept": "application/octet-stream"},
                        follow_redirects=True,
                    )
                    if baixa.status_code == 200:
                        manifesto = yaml.safe_load(baixa.text)
                    break
            releases.append(_para_release(item, manifesto))
        return releases
