"""Auth do motor por-run (multi-provedor, trilha O): bypass do ccr p/ assinatura/API direta."""

from __future__ import annotations

import pytest

from roboto.engines.auth import (
    API_KEY_ENV,
    OAUTH_TOKEN_ENV,
    bypasses_ccr,
    resolve_engine_auth,
)
from roboto.engines.claude_code import ClaudeCodeEngine
from roboto.llm.providers import (
    ProviderAccount,
    ProviderKind,
    default_openrouter_account,
    merge_accounts,
)


def _accounts() -> dict[str, ProviderAccount]:
    return merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(id="anthropic", kind=ProviderKind.ANTHROPIC_API, api_key="an-key"),
            ProviderAccount(
                id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="oauth-t"
            ),
            ProviderAccount(id="vazia", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION),  # sem credencial
        ],
    )


def test_sem_virgula_passa_direto() -> None:
    auth = resolve_engine_auth("qwen/qwen3-coder-next", _accounts())
    assert auth.model == "qwen/qwen3-coder-next"
    assert auth.env_set == {} and auth.env_unset == ()
    assert auth.account_id == ""


def test_prefixo_de_provider_do_ccr_nao_e_interceptado() -> None:
    # "openrouter" é conta de GATEWAY (e nome de provider do ccr) — não faz bypass no motor.
    auth = resolve_engine_auth("openrouter,qwen/qwen3-coder", _accounts())
    assert auth.model == "openrouter,qwen/qwen3-coder"  # intacto p/ o ccr rotear
    assert auth.account_id == ""


def test_conta_bloqueada_nao_faz_bypass() -> None:
    accounts = merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(
                id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="t", blocked=True
            )
        ],
    )
    auth = resolve_engine_auth("max,claude-sonnet-4.6", accounts)
    assert auth.account_id == ""  # bloqueada → caminho legado (ccr), sem bypass
    assert auth.model == "max,claude-sonnet-4.6"
    assert bypasses_ccr("max,claude-sonnet-4.6", accounts) is False


def test_papel_motor_desligado_nao_faz_bypass() -> None:
    accounts = merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(
                id="max",
                kind=ProviderKind.ANTHROPIC_SUBSCRIPTION,
                oauth_token="t",
                use_engine=False,
            )
        ],
    )
    auth = resolve_engine_auth("max,claude-sonnet-4.6", accounts)
    assert auth.account_id == ""  # papel motor off → sem bypass
    assert auth.env_set == {}


def test_assinatura_faz_bypass_e_seta_oauth() -> None:
    auth = resolve_engine_auth("max,claude-sonnet-4.6", _accounts())
    assert auth.model == "claude-sonnet-4.6"  # pelado (sem prefixo de conta)
    assert auth.via_subscription is True
    assert auth.account_id == "max"
    assert auth.env_set == {OAUTH_TOKEN_ENV: "oauth-t"}
    # precedência: ANTHROPIC_API_KEY vence OAuth → tem que sair, junto com o ccr
    assert API_KEY_ENV in auth.env_unset
    assert "ANTHROPIC_BASE_URL" in auth.env_unset
    assert "ANTHROPIC_AUTH_TOKEN" in auth.env_unset


def test_api_direta_seta_api_key_e_tira_ccr() -> None:
    auth = resolve_engine_auth("anthropic,claude-sonnet-4.6", _accounts())
    assert auth.model == "claude-sonnet-4.6"
    assert auth.via_subscription is False
    assert auth.env_set == {API_KEY_ENV: "an-key"}
    assert "ANTHROPIC_BASE_URL" in auth.env_unset
    assert API_KEY_ENV not in auth.env_unset  # estamos DEFININDO a key, não removendo


def test_conta_sem_credencial_nao_intercepta() -> None:
    auth = resolve_engine_auth("vazia,claude-x", _accounts())
    assert auth.model == "vazia,claude-x"  # cai no legado (ccr)
    assert auth.account_id == ""


def test_bypasses_ccr_so_para_conta_de_motor() -> None:
    # o guard de modelo (pin_or_fallback) usa isto: conta de motor bypassa o ccr → NÃO validar
    # contra a lista do ccr (senão "max,sonnet" cairia pro OpenRouter achando o modelo inválido).
    accts = _accounts()
    assert bypasses_ccr("max,sonnet", accts) is True  # assinatura
    assert bypasses_ccr("anthropic,claude-sonnet-4.6", accts) is True  # API direta
    assert bypasses_ccr("openrouter,qwen/qwen3-coder", accts) is False  # ccr
    assert bypasses_ccr("qwen/qwen3-coder", accts) is False  # sem prefixo → ccr
    assert bypasses_ccr("vazia,claude-x", accts) is False  # conta sem credencial → ccr


def test_engine_resolve_auth_assinatura_nao_seta_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # assinatura: seta só o OAuth (+ neutraliza API_KEY). NÃO emite ANTHROPIC_BASE_URL — o env
    # herdado já está LIMPO (entrypoint não exporta mais o ccr global), e "" confundiria o CLI
    # (era a causa de TODO run cair no ccr → 401). Ver claude_code._resolve_auth.
    monkeypatch.delenv("ROBOTO_CCR_BASE_URL", raising=False)
    engine = ClaudeCodeEngine(model="max,claude-sonnet-4.6", accounts=_accounts())
    model, env = engine._resolve_auth("max,claude-sonnet-4.6")
    assert model == "claude-sonnet-4.6"
    assert env[OAUTH_TOKEN_ENV] == "oauth-t"
    assert env[API_KEY_ENV] == ""  # neutralizada
    assert "ANTHROPIC_BASE_URL" not in env  # NÃO forçamos base_url vazio


def test_engine_resolve_auth_legado_sem_ccr_nao_mexe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ROBOTO_CCR_BASE_URL", raising=False)
    engine = ClaudeCodeEngine(model="qwen/qwen3-coder", accounts=_accounts())
    model, env = engine._resolve_auth("qwen/qwen3-coder")
    assert model == "qwen/qwen3-coder"
    assert env == {}  # sem ccr configurado → herda o ambiente, sem crash do SDK


def test_engine_resolve_auth_legado_injeta_ccr_por_run(monkeypatch: pytest.MonkeyPatch) -> None:
    # com o ccr no ar, o caminho legado/OpenRouter aponta EXPLICITAMENTE pro ccr (o env herdado não
    # tem mais o base_url global) — é o que faz o OpenRouter continuar funcionando por-run.
    monkeypatch.setenv("ROBOTO_CCR_BASE_URL", "http://127.0.0.1:3456")
    monkeypatch.setenv("ROBOTO_CCR_AUTH_TOKEN", "sk-ccr-noop")
    engine = ClaudeCodeEngine(model="openrouter,qwen/qwen3-coder", accounts=_accounts())
    model, env = engine._resolve_auth("openrouter,qwen/qwen3-coder")
    assert model == "openrouter,qwen/qwen3-coder"
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:3456"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-ccr-noop"


def test_engine_sem_contas_e_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ROBOTO_CCR_BASE_URL", raising=False)
    engine = ClaudeCodeEngine(model="max,claude")  # sem accounts configuradas
    model, env = engine._resolve_auth("max,claude")
    assert model == "max,claude" and env == {}
