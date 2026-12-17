"""Login de assinatura Claude via OAuth 2.0 PKCE DIRETO (sem o CLI, sem screen-scraping).

Cobre os helpers PUROS (make_pkce/build_authorize_url/parse_code/build_token_payload/
parse_token_response) e o fluxo start→submit com o POST INJETADO (sem rede, tier-1)."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import pytest

from roboto.app.claude_login import (
    OAUTH_CLIENT_ID,
    OAUTH_REDIRECT_URI,
    ClaudeLogin,
    build_authorize_url,
    build_token_payload,
    make_pkce,
    parse_code,
    parse_token_full,
    parse_token_response,
)
from roboto.result import Err, Ok


def test_make_pkce_challenge_e_sha256_sem_padding() -> None:
    verifier, challenge = make_pkce(gen_verifier=lambda: "a" * 64)
    esperado = base64.urlsafe_b64encode(hashlib.sha256(b"a" * 64).digest()).decode().rstrip("=")
    assert challenge == esperado
    assert "=" not in challenge  # base64url sem padding


def test_make_pkce_tamanho_do_verifier_no_intervalo() -> None:
    verifier, _ = make_pkce()
    assert 43 <= len(verifier) <= 128  # RFC 7636


def test_build_authorize_url_tem_todos_os_parametros() -> None:
    url = build_authorize_url(
        client_id="cid-123",
        redirect_uri="https://console.anthropic.com/oauth/code/callback",
        scope="user:inference user:profile",
        challenge="CHAL",
        state="STATE",
    )
    qs = parse_qs(urlparse(url).query)
    assert qs["client_id"] == ["cid-123"]
    assert qs["redirect_uri"] == ["https://console.anthropic.com/oauth/code/callback"]
    assert qs["scope"] == ["user:inference user:profile"]
    assert qs["code_challenge"] == ["CHAL"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] == ["STATE"]
    assert qs["response_type"] == ["code"]
    # redirect_uri aparece url-encoded na string crua (não com `/` ou `:` crus)
    assert "redirect_uri=https%3A%2F%2Fconsole.anthropic.com" in url


def test_parse_code_separa_code_e_state() -> None:
    assert parse_code("abc#xyz") == ("abc", "xyz")


def test_parse_code_sem_state() -> None:
    assert parse_code("abc") == ("abc", None)


def test_parse_code_apara_espacos() -> None:
    assert parse_code("  abc#xyz  ") == ("abc", "xyz")


def test_build_token_payload_tem_os_campos_do_grant() -> None:
    payload = build_token_payload(
        "the-code",
        "the-verifier",
        client_id="cid-123",
        redirect_uri="https://cb",
        state="st",
    )
    assert payload["grant_type"] == "authorization_code"
    assert payload["code"] == "the-code"
    assert payload["code_verifier"] == "the-verifier"
    assert payload["client_id"] == "cid-123"
    assert payload["redirect_uri"] == "https://cb"
    assert payload["state"] == "st"


def test_build_token_payload_sem_state_omite_o_campo() -> None:
    payload = build_token_payload("c", "v", client_id="cid", redirect_uri="https://cb")
    assert "state" not in payload


def test_parse_token_response_extrai_o_sk_ant() -> None:
    assert parse_token_response({"access_token": "sk-ant-oat01-XYZ"}) == "sk-ant-oat01-XYZ"


def test_parse_token_response_rejeita_formato_invalido() -> None:
    assert parse_token_response({"access_token": "nope"}) is None
    assert parse_token_response({}) is None
    assert parse_token_response({"access_token": 123}) is None


def test_parse_token_full_extrai_access_refresh_e_calcula_expires() -> None:
    # #455: a troca também traz refresh_token + expires_in (segundos) — guardamos os TRÊS. O
    # expires_in vira expires_at_ms ABSOLUTO a partir do now_ms injetado (determinístico).
    out = parse_token_full(
        {"access_token": "sk-ant-oat01-A", "refresh_token": "sk-ant-ort-R", "expires_in": 28800},
        now_ms=1_000_000,
    )
    assert out is not None
    assert out.access == "sk-ant-oat01-A"
    assert out.refresh == "sk-ant-ort-R"
    assert out.expires_at_ms == 1_000_000 + 28800 * 1000


def test_parse_token_full_sem_refresh_ou_expires_degrada() -> None:
    # resposta mínima (só access): refresh "" e expires 0 — o auto-refresh degrada, não quebra
    out = parse_token_full({"access_token": "sk-ant-oat01-A"}, now_ms=42)
    assert out is not None
    assert out.access == "sk-ant-oat01-A"
    assert out.refresh == ""
    assert out.expires_at_ms == 0
    # access inválido → None (nunca inventa)
    assert parse_token_full({"access_token": "lixo"}, now_ms=0) is None


def _fake_post(status: int, body: dict[str, object]) -> object:
    captured: dict[str, object] = {}

    async def post(url: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        captured["url"] = url
        captured["payload"] = payload
        return status, body

    post.captured = captured  # type: ignore[attr-defined]
    return post


@pytest.mark.asyncio
async def test_fluxo_start_devolve_login_e_url() -> None:
    login = ClaudeLogin(
        gen_verifier=lambda: "v" * 64, gen_state=lambda: "STATE", post=_fake_post(200, {}),
    )
    res = await login.start()
    assert isinstance(res, Ok)
    assert res.value["login_id"] == "login-1"
    qs = parse_qs(urlparse(res.value["url"]).query)
    assert qs["client_id"] == [OAUTH_CLIENT_ID]
    assert qs["state"] == ["STATE"]
    assert qs["redirect_uri"] == [OAUTH_REDIRECT_URI]


@pytest.mark.asyncio
async def test_fluxo_submit_troca_codigo_por_token() -> None:
    post = _fake_post(
        200,
        {"access_token": "sk-ant-oat01-XYZ", "refresh_token": "sk-ant-ort-R", "expires_in": 28800},
    )
    login = ClaudeLogin(
        gen_verifier=lambda: "v" * 64, gen_state=lambda: "STATE", post=post,
        now_ms=lambda: 1_000_000,
    )
    start = await login.start()
    assert isinstance(start, Ok)
    tok = await login.submit(start.value["login_id"], "thecode#STATE")
    assert isinstance(tok, Ok)
    # #455: o submit devolve o TRIO (access + refresh + expires), não só o access
    assert tok.value.access == "sk-ant-oat01-XYZ"
    assert tok.value.refresh == "sk-ant-ort-R"
    assert tok.value.expires_at_ms == 1_000_000 + 28800 * 1000
    # o POST recebeu o code SEM o #state e o verifier guardado
    payload = post.captured["payload"]  # type: ignore[attr-defined]
    assert payload["code"] == "thecode"
    assert payload["code_verifier"] == "v" * 64
    assert payload["grant_type"] == "authorization_code"


@pytest.mark.asyncio
async def test_fluxo_submit_sessao_de_uso_unico() -> None:
    post = _fake_post(200, {"access_token": "sk-ant-oat01-XYZ"})
    login = ClaudeLogin(gen_verifier=lambda: "v" * 64, post=post)
    start = await login.start()
    assert isinstance(start, Ok)
    lid = start.value["login_id"]
    assert isinstance(await login.submit(lid, "code"), Ok)
    # a sessão foi consumida — segunda tentativa falha
    again = await login.submit(lid, "code")
    assert isinstance(again, Err)


@pytest.mark.asyncio
async def test_fluxo_submit_erro_do_provedor_sem_vazar_token() -> None:
    post = _fake_post(400, {"error": "invalid_grant"})
    login = ClaudeLogin(post=post)
    start = await login.start()
    assert isinstance(start, Ok)
    tok = await login.submit(start.value["login_id"], "expirado#x")
    assert isinstance(tok, Err)
    assert "invalid_grant" in tok.error.message
    assert "sk-ant" not in tok.error.message  # nunca vaza token/segredo


@pytest.mark.asyncio
async def test_fluxo_submit_429_rate_limit_mensagem_clara_e_mantem_sessao() -> None:
    # 429 da Anthropic: não é erro do código e não consome a sessão. Mensagem clara de rate-limit;
    # sessão segue viva p/ reenviar após o cooldown (sem gerar link de novo). #455
    post = _fake_post(429, {"type": "rate_limit_error", "message": "Rate limited."})
    login = ClaudeLogin(gen_verifier=lambda: "v" * 64, gen_state=lambda: "STATE", post=post)
    start = await login.start()
    assert isinstance(start, Ok)
    lid = start.value["login_id"]
    tok = await login.submit(lid, "thecode#STATE")
    assert isinstance(tok, Err)
    assert tok.error.kind == "rate_limit"
    assert "429" in tok.error.message and "aguarde" in tok.error.message.lower()
    # sessão PRESERVADA: uma segunda tentativa ainda acha a sessão (não cai em "inexistente")
    again = await login.submit(lid, "thecode#STATE")
    assert isinstance(again, Err) and again.error.kind == "rate_limit"


@pytest.mark.asyncio
async def test_fluxo_submit_login_desconhecido() -> None:
    login = ClaudeLogin(post=_fake_post(200, {"access_token": "sk-ant-oat01-XYZ"}))
    tok = await login.submit("login-inexistente", "code")
    assert isinstance(tok, Err)
    assert "inexistente ou expirada" in tok.error.message


def test_available_true_sem_cli() -> None:
    # OAuth direto não precisa do binário `claude` — back-compat.
    assert ClaudeLogin.available() is True
