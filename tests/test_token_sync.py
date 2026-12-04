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
    write_credentials,
)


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
