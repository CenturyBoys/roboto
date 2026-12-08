"""Parsers do login mágico de assinatura Claude (puro — sem o CLI)."""

from __future__ import annotations

from roboto.app.claude_login import find_auth_url, find_token

# saída real capturada do `claude setup-token` (com quebras de linha do PTY)
_REAL = (
    "Welcome to Claude Code v2.1.197\n\nOpening browser to sign in…\n"
    "Browser didn't open? Use the url below to sign in\n\n"
    "https://claude.com/cai/oauth/authorize?code=true&client_id=9d1c250a-e61b-44d9-88ed"
    "&response_type=code&redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode"
    "%2Fcallback&scope=user%3Ainference&code_challenge=wVt10&state=OeaIm\n\n"
    "Paste code here if prompted >"
)


def test_acha_o_link_de_autorizacao() -> None:
    url = find_auth_url(_REAL)
    assert url.startswith("https://claude.com/cai/oauth/authorize?")
    assert "client_id=9d1c250a" in url
    assert " " not in url  # não pegou lixo depois do link


def test_sem_link_devolve_vazio() -> None:
    assert find_auth_url("nenhum link aqui") == ""


# bug real: o PTY quebra a URL em linhas (wrap de 80 col) e truncava o link → "Missing redirect_uri"
_WRAPPED = (
    "Browser didn't open? Use the url below\n\n"
    "https://claude.com/cai/oauth/authorize?code=true&client_id=9d1c250a-e61b-44d9-88\n"
    "ed-5944d1962f5e&response_type=code&redirect_uri=https%3A%2F%2Fplatform.claude.co\n"
    "m%2Foauth%2Fcode%2Fcallback&scope=user%3Ainference&state=OeaIm\n\n"
    "Paste code here if prompted >"
)


def test_url_quebrada_pelo_pty_e_rejuntada() -> None:
    url = find_auth_url(_WRAPPED)
    assert "\n" not in url  # não truncou na quebra
    assert "client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e" in url  # client_id inteiro
    assert "redirect_uri=" in url  # o parâmetro que faltava
    assert url.endswith("state=OeaIm")  # pegou até o fim, parou na linha em branco


# bug real: o Claude CLI embrulha o link num hyperlink OSC 8 (\x1b]8;;URL\x07 texto \x1b]8;;\x07).
# O `\S*` ingênuo engolia o BEL + a URL duplicada + o fecha-OSC → link com %07…%1B]8;; (inválido).
_URL = (
    "https://claude.ai/oauth/authorize?code=true&client_id=9d1c250a"
    "&response_type=code&state=OeaIm"
)
_OSC8 = f"Use the url below\n\n\x1b]8;;{_URL}\x07{_URL}\x1b]8;;\x07\n\nPaste code here >"


def test_link_envolvido_em_hyperlink_osc8_sai_limpo() -> None:
    url = find_auth_url(_OSC8)
    assert url == _URL  # sem BEL, sem ESC, sem duplicar, sem o fecha-OSC
    assert "\x07" not in url and "\x1b" not in url
    assert url.count("https://") == 1  # não duplicou


def test_acha_o_token_oat() -> None:
    out = "Success! Your token:\nsk-ant-oat01-ABCdef_0123456789-xyz\nGuarde com segurança."
    assert find_token(out) == "sk-ant-oat01-ABCdef_0123456789-xyz"


def test_sem_token_devolve_vazio() -> None:
    assert find_token("código inválido, tente de novo") == ""


def test_prefere_oat_quando_ha_access_token_antes() -> None:
    # REGRESSÃO: o setup-token cospe um access token (sk-ant-at…) ANTES do durável (sk-ant-oat…).
    # O parser tem de pegar o DURÁVEL — o access token responde "Not logged in" no motor.
    out = (
        "Logged in.\n"
        "access token: sk-ant-at01-SHORTxxxxxxxxxxxxxxxxxx\n"
        "Your long-lived token:\n"
        "sk-ant-oat01-DURABLEyyyyyyyyyyyyyyyyyy\n"
    )
    assert find_token(out) == "sk-ant-oat01-DURABLEyyyyyyyyyyyyyyyyyy"
