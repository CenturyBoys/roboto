"""Auto-refresh do token de assinatura — parse do credentials.json (puro, sem I/O do daemon)."""

from __future__ import annotations

import json
from pathlib import Path

from roboto.app.token_sync import (
    Credentials,
    build_refresh_payload,
    fresher,
    needs_refresh,
    parse_refresh_response,
    read_credentials,
    read_oauth_token,
    refresh_oauth,
    sync_subscription_token,
    write_credentials,
)

_MIN = 60 * 1000  # 1 minuto em ms


async def _async_append(bucket: list[str], value: str) -> None:
    bucket.append(value)


async def _async_noop() -> None:
    return None


def _host_file(tmp_path, access: str, refresh: str, exp_ms: int) -> str:  # type: ignore[no-untyped-def]
    p = str(tmp_path / "host-credentials.json")
    write_credentials(p, Credentials(access, refresh, exp_ms))
    return p


async def test_sync_renova_dentro_da_margem_e_hot_reload(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # token vence em 5min (dentro da margem de 20min) + tem refreshToken → RENOVA, grava cache,
    # hot-reload da conta, chama on_refresh.
    now = 1_000_000
    host = _host_file(tmp_path, "sk-ant-oat-OLD", "sk-ant-ort-R", now + 5 * _MIN)
    cache = str(tmp_path / "cache.json")
    saved: list[str] = []
    refreshed: list[bool] = []

    async def _post(url, payload):  # type: ignore[no-untyped-def]
        assert payload["refresh_token"] == "sk-ant-ort-R"
        return 200, {"access_token": "sk-ant-oat-NEW", "refresh_token": "sk-ant-ort-R2",
                     "expires_in": 28800}

    cur = await sync_subscription_token(
        seed_token="sk-ant-oat-OLD", save_token=lambda t: _async_append(saved, t),
        post=_post, now_ms=now, host_path=host, cache_path=cache, margin_ms=20 * _MIN,
        on_refresh=lambda: refreshed.append(True),
    )
    assert cur is not None and cur.access_token == "sk-ant-oat-NEW"
    assert saved == ["sk-ant-oat-NEW"]  # hot-reload da conta
    assert refreshed == [True]
    assert read_credentials(cache).access_token == "sk-ant-oat-NEW"  # cache persistido (rotação)


async def test_sync_margem_pequena_nao_renova_mas_propaga_host(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # token do host com 60min de TTL + margem padrão (20min) → NÃO renova (post proibido), mas
    # PROPAGA o token do host p/ a conta (seed diferente) via hot-reload.
    now = 1_000_000
    host = _host_file(tmp_path, "sk-ant-oat-HOST", "sk-ant-ort-R", now + 60 * _MIN)
    saved: list[str] = []

    async def _post_proibido(url, payload):  # type: ignore[no-untyped-def]
        raise AssertionError("não deveria renovar com margem pequena e TTL folgado")

    cur = await sync_subscription_token(
        seed_token="sk-ant-oat-STALE", save_token=lambda t: _async_append(saved, t),
        post=_post_proibido, now_ms=now, host_path=host,
        cache_path=str(tmp_path / "c.json"), margin_ms=20 * _MIN,
    )
    assert cur is not None and cur.access_token == "sk-ant-oat-HOST"
    assert saved == ["sk-ant-oat-HOST"]  # propagou host → conta


async def test_sync_margem_grande_de_prespawn_forca_refresh(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # O CORAÇÃO DO FIX: mesmo token (40min de TTL). Com a margem do TICK (20min) NÃO renovaria;
    # com a margem PRÉ-SPAWN (60min) RENOVA — garante TTL cheio no spawn (anti-401-mid-run).
    now = 1_000_000
    host = _host_file(tmp_path, "sk-ant-oat-HOST", "sk-ant-ort-R", now + 40 * _MIN)

    async def _post(url, payload):  # type: ignore[no-untyped-def]
        return 200, {"access_token": "sk-ant-oat-FRESH", "expires_in": 28800}

    tick = await sync_subscription_token(  # margem do tick (20min): 40 > 20 → não renova
        seed_token="x", save_token=lambda t: _async_noop(), post=_post, now_ms=now,
        host_path=host, cache_path=str(tmp_path / "a.json"), margin_ms=20 * _MIN,
    )
    assert tick is not None and tick.access_token == "sk-ant-oat-HOST"  # NÃO renovou

    pre = await sync_subscription_token(  # margem pré-spawn (60min): 40 < 60 → renova
        seed_token="x", save_token=lambda t: _async_noop(), post=_post, now_ms=now,
        host_path=host, cache_path=str(tmp_path / "b.json"), margin_ms=60 * _MIN,
    )
    assert pre is not None and pre.access_token == "sk-ant-oat-FRESH"  # RENOVOU no pré-spawn


async def test_sync_semente_da_conta_renova_e_grava_trio_de_volta(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # #455 (coração do fix): SEM arquivo do host (container do cockpit) — a semente vem da CONTA
    # (seed_token + seed_refresh + seed_expires). Com refresh perto de vencer, RENOVA e grava o TRIO
    # novo (access + refresh rotacionado + novo expires) de volta via save_credentials.
    now = 1_000_000
    saved_full: list[Credentials] = []
    saved_access: list[str] = []

    async def _post(url, payload):  # type: ignore[no-untyped-def]
        assert payload["refresh_token"] == "sk-ant-ort-R"
        return 200, {"access_token": "sk-ant-oat-NEW", "refresh_token": "sk-ant-ort-R2",
                     "expires_in": 28800}

    async def _save_full(c: Credentials) -> object:
        saved_full.append(c)
        return None

    cur = await sync_subscription_token(
        seed_token="sk-ant-oat-OLD", seed_refresh="sk-ant-ort-R",
        seed_expires_at_ms=now + 5 * _MIN,  # vence em 5min → dentro da margem de 20min
        save_token=lambda t: _async_append(saved_access, t), save_credentials=_save_full,
        post=_post, now_ms=now,
        host_path=str(tmp_path / "ausente.json"), cache_path=str(tmp_path / "cache.json"),
        margin_ms=20 * _MIN,
    )
    assert cur is not None and cur.access_token == "sk-ant-oat-NEW"
    # gravou o TRIO completo de volta na conta (não só o access) — fecha o laço de 401/~8h
    assert len(saved_full) == 1
    assert saved_full[0].access_token == "sk-ant-oat-NEW"
    assert saved_full[0].refresh_token == "sk-ant-ort-R2"  # rotacionou
    assert saved_full[0].expires_at_ms == now + 28800 * 1000
    assert saved_access == []  # quando renova, usa save_credentials (não o save_token de access)


async def test_sync_sem_refresh_token_degrada_sem_quebrar(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # conta antiga (pré-#455): só access, SEM refresh. Mesmo vencido, NÃO renova (post proibido) e
    # não quebra — degrada p/ o comportamento de hoje (precisaria de re-login manual).
    now = 1_000_000

    async def _post_proibido(url, payload):  # type: ignore[no-untyped-def]
        raise AssertionError("sem refresh_token não deveria tentar renovar")

    cur = await sync_subscription_token(
        seed_token="sk-ant-oat-OLD", seed_refresh="", seed_expires_at_ms=now - _MIN,  # já venceu
        save_token=lambda t: _async_noop(), save_credentials=lambda c: _async_noop(),
        post=_post_proibido, now_ms=now,
        host_path=str(tmp_path / "ausente.json"), cache_path=str(tmp_path / "c.json"),
        margin_ms=20 * _MIN,
    )
    assert cur is not None and cur.access_token == "sk-ant-oat-OLD"  # mantém o velho, não quebra


def _write(p: Path, obj: object) -> str:
    p.write_text(json.dumps(obj))
    return str(p)


def test_le_access_token(tmp_path: Path) -> None:
    f = _write(tmp_path / "c.json", {"claudeAiOauth": {"accessToken": "sk-ant-oat01-ABC", "x": 1}})
    assert read_oauth_token(f) == "sk-ant-oat01-ABC"


def test_arquivo_ausente_vazio() -> None:
    assert read_oauth_token("/nao/existe/c.json") == ""


def test_json_invalido_vazio(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{nao é json")
    assert read_oauth_token(str(p)) == ""


def test_sem_campo_vazio(tmp_path: Path) -> None:
    assert read_oauth_token(_write(tmp_path / "c.json", {"outro": {}})) == ""
    assert read_oauth_token(_write(tmp_path / "d.json", {"claudeAiOauth": {}})) == ""


def test_token_de_formato_estranho_vazio(tmp_path: Path) -> None:
    # só aceita sk-ant-* (evita gravar lixo como se fosse token)
    f = _write(tmp_path / "c.json", {"claudeAiOauth": {"accessToken": "qualquer-coisa"}})
    assert read_oauth_token(f) == ""


# ---- host-INdependente (#2): refresh pelo container ----

def test_read_credentials_completo(tmp_path: Path) -> None:
    f = _write(tmp_path / "c.json", {"claudeAiOauth": {
        "accessToken": "sk-ant-oat01-A", "refreshToken": "rt-1", "expiresAt": 1700}})
    c = read_credentials(f)
    assert c is not None
    assert (c.access_token, c.refresh_token, c.expires_at_ms) == ("sk-ant-oat01-A", "rt-1", 1700)


def test_fresher_escolhe_maior_expiry() -> None:
    velho = Credentials("sk-ant-oat01-velho", "rt", 1000)
    novo = Credentials("sk-ant-oat01-novo", "rt", 5000)
    assert fresher(velho, novo) is novo
    assert fresher(novo, velho) is novo
    assert fresher(None, velho) is velho
    assert fresher(None, None) is None


def test_needs_refresh_margem() -> None:
    c = Credentials("sk-ant-oat01-A", "rt", expires_at_ms=100_000)
    assert needs_refresh(c, now_ms=100_000 - 10 * 60 * 1000)  # 10min p/ vencer < margem 20min
    assert not needs_refresh(c, now_ms=100_000 - 60 * 60 * 1000)  # 60min p/ vencer > margem
    assert needs_refresh(Credentials("sk-ant-oat01-A", "rt", 0), now_ms=0)  # expiry desconhecido


def test_parse_refresh_response_calcula_expiry() -> None:
    out = parse_refresh_response(
        {"access_token": "sk-ant-oat01-NOVO", "refresh_token": "rt-2", "expires_in": 3600},
        now_ms=1_000_000,
    )
    assert out is not None
    assert out.access_token == "sk-ant-oat01-NOVO"
    assert out.refresh_token == "rt-2"
    assert out.expires_at_ms == 1_000_000 + 3600 * 1000


def test_parse_refresh_mantem_refresh_antigo_se_ausente() -> None:
    out = parse_refresh_response(
        {"access_token": "sk-ant-oat01-NOVO", "expires_in": 60}, now_ms=0, prev_refresh="rt-old")
    assert out is not None and out.refresh_token == "rt-old"


def test_parse_refresh_rejeita_sem_access_token() -> None:
    assert parse_refresh_response({"refresh_token": "rt"}, now_ms=0) is None
    assert parse_refresh_response({"access_token": "lixo"}, now_ms=0) is None


def test_build_refresh_payload() -> None:
    assert build_refresh_payload("rt-1", "cid-9") == {
        "grant_type": "refresh_token", "refresh_token": "rt-1", "client_id": "cid-9"}


async def test_refresh_oauth_sucesso() -> None:
    chamadas: list[tuple[str, dict[str, object]]] = []

    async def fake_post(url: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        chamadas.append((url, payload))
        return 200, {
            "access_token": "sk-ant-oat01-NOVO", "refresh_token": "rt-2", "expires_in": 100}

    out = await refresh_oauth("rt-1", now_ms=500, post=fake_post, token_url="u", client_id="cid")
    assert out is not None and out.access_token == "sk-ant-oat01-NOVO"
    assert out.expires_at_ms == 500 + 100 * 1000
    assert chamadas[0][1]["refresh_token"] == "rt-1"  # usou o refresh_token certo


async def test_refresh_oauth_best_effort_em_falha() -> None:
    async def http_500(url: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        return 500, {"error": "nope"}

    async def explode(url: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        raise RuntimeError("rede caiu")

    assert await refresh_oauth("rt", now_ms=0, post=http_500) is None  # status != 200 → None
    assert await refresh_oauth("rt", now_ms=0, post=explode) is None  # exceção → None (não quebra)
    assert await refresh_oauth("", now_ms=0, post=http_500) is None  # sem refresh_token → None


def test_write_e_read_roundtrip(tmp_path: Path) -> None:
    c = Credentials("sk-ant-oat01-A", "rt-9", 4242)
    dest = tmp_path / "sub" / "cache.json"  # cria o diretório
    assert write_credentials(str(dest), c) is True
    assert read_credentials(str(dest)) == c


def test_write_preserva_campos_do_cli(tmp_path: Path) -> None:
    # seat dedicado (A): o CLI escreve scopes/subscriptionType; ao regravar a linhagem, o container
    # só atualiza os 3 campos OAuth e PRESERVA o resto — senão o credentials.json do bot quebraria.
    dest = tmp_path / ".credentials.json"
    dest.write_text(json.dumps({
        "claudeAiOauth": {
            "accessToken": "sk-ant-oat01-OLD",
            "refreshToken": "rt-OLD",
            "expiresAt": 1,
            "scopes": ["user:inference"],
            "subscriptionType": "max",
        },
        "outraChave": {"mantida": True},
    }))
    assert write_credentials(str(dest), Credentials("sk-ant-oat01-NEW", "rt-NEW", 9999)) is True
    data = json.loads(dest.read_text())
    o = data["claudeAiOauth"]
    assert o["accessToken"] == "sk-ant-oat01-NEW"  # 3 campos OAuth atualizados
    assert o["refreshToken"] == "rt-NEW"
    assert o["expiresAt"] == 9999
    assert o["scopes"] == ["user:inference"]  # extras do CLI preservados
    assert o["subscriptionType"] == "max"
    assert data["outraChave"] == {"mantida": True}  # chaves top-level preservadas
