"""Auth do motor por-run (multi-provedor, trilha O): bypass do ccr p/ assinatura/API direta."""

from __future__ import annotations

from roboto.engines.auth import (
    API_KEY_ENV,
    OAUTH_TOKEN_ENV,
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


def test_engine_resolve_auth_neutraliza_env_herdado_com_vazio() -> None:
    # ClaudeAgentOptions.env só SOBREPÕE o ambiente herdado; as vars a remover viram "" (string
    # vazia) p/ neutralizar a precedência do API_KEY sobre o token de assinatura.
    engine = ClaudeCodeEngine(model="max,claude-sonnet-4.6", accounts=_accounts())
    model, env = engine._resolve_auth("max,claude-sonnet-4.6")
    assert model == "claude-sonnet-4.6"
    assert env is not None
    assert env[OAUTH_TOKEN_ENV] == "oauth-t"
    assert env[API_KEY_ENV] == ""  # neutralizada
    assert env["ANTHROPIC_BASE_URL"] == ""


def test_engine_resolve_auth_legado_nao_mexe_no_env() -> None:
    engine = ClaudeCodeEngine(model="qwen/qwen3-coder", accounts=_accounts())
    model, env = engine._resolve_auth("qwen/qwen3-coder")
    assert model == "qwen/qwen3-coder"
    # {} (não None): herda o ambiente (ccr) IGUAL, mas sem o crash do SDK ≥0.2.189 em `{**None}`.
    assert env == {}


def test_engine_sem_contas_e_passthrough() -> None:
    engine = ClaudeCodeEngine(model="max,claude")  # sem accounts configuradas
    model, env = engine._resolve_auth("max,claude")
    assert model == "max,claude" and env == {}
