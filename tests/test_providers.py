"""Domínio de contas de provedor (multi-provedor, trilha O) — puro, sem rede."""

from __future__ import annotations

from roboto.llm.providers import (
    DEFAULT_ACCOUNT_ID,
    ProviderAccount,
    ProviderKind,
    accounts_from_json,
    accounts_to_json,
    default_openrouter_account,
    merge_accounts,
    with_secret,
)


def test_conta_openrouter_default_serve_gateway_nao_motor() -> None:
    acc = default_openrouter_account("sk-or-x")
    assert acc.id == DEFAULT_ACCOUNT_ID
    assert acc.kind is ProviderKind.OPENROUTER
    assert acc.supports_gateway is True  # tem API key
    assert acc.supports_engine is False  # OpenRouter não é plano de motor
    assert acc.effective_base_url() == "https://openrouter.ai/api/v1"


def test_assinatura_serve_motor_nao_gateway() -> None:
    sub = ProviderAccount(
        id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="oauth-t"
    )
    assert sub.supports_gateway is False  # assinatura não serve o endpoint cru
    assert sub.supports_engine is True  # via OAuth do CLI


def test_anthropic_api_serve_os_dois_planos() -> None:
    api = ProviderAccount(id="anthropic", kind=ProviderKind.ANTHROPIC_API, api_key="ak")
    assert api.supports_gateway is True
    assert api.supports_engine is True
    assert api.effective_base_url() == "https://api.anthropic.com"


def test_base_url_override_vence_o_default() -> None:
    acc = ProviderAccount(
        id="local", kind=ProviderKind.OPENAI_API, api_key="k", base_url="http://127.0.0.1:1234/v1"
    )
    assert acc.effective_base_url() == "http://127.0.0.1:1234/v1"


def test_redacted_nao_expoe_segredo() -> None:
    acc = ProviderAccount(id="x", kind=ProviderKind.OPENAI_API, api_key="segredo", label="X")
    pub = acc.redacted()
    assert "segredo" not in str(pub)
    assert pub["has_api_key"] is True
    assert pub["has_oauth_token"] is False
    assert pub["supports_gateway"] is True


def test_accounts_from_json_pula_entrada_malformada() -> None:
    raw = accounts_to_json(
        [
            ProviderAccount(id="openai", kind=ProviderKind.OPENAI_API, api_key="k"),
        ]
    )
    accounts = accounts_from_json(raw)
    assert len(accounts) == 1
    assert accounts[0].id == "openai"
    # entrada sem id ou com kind inválido é ignorada; JSON quebrado → lista vazia
    assert accounts_from_json('[{"kind":"openai_api"}, {"id":"y","kind":"zzz"}]') == []
    assert accounts_from_json("{nao é json}") == []
    assert accounts_from_json("") == []


def test_accounts_roundtrip_preserva_segredo() -> None:
    orig = [
        ProviderAccount(id="a", kind=ProviderKind.ANTHROPIC_API, api_key="ak", label="Anthropic"),
        ProviderAccount(id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="tok"),
    ]
    back = accounts_from_json(accounts_to_json(orig))
    assert [a.id for a in back] == ["a", "max"]
    assert back[0].api_key == "ak"
    assert back[1].oauth_token == "tok"


def test_merge_accounts_extra_sobrepoe_por_id() -> None:
    default = default_openrouter_account("key1")
    extra = ProviderAccount(id=DEFAULT_ACCOUNT_ID, kind=ProviderKind.OPENROUTER, api_key="key2")
    registry = merge_accounts(default, [extra])
    assert registry[DEFAULT_ACCOUNT_ID].api_key == "key2"  # extra venceu


def test_with_secret_e_imutavel() -> None:
    acc = ProviderAccount(id="a", kind=ProviderKind.ANTHROPIC_API)
    novo = with_secret(acc, api_key="nova")
    assert acc.api_key == ""  # original intacto
    assert novo.api_key == "nova"
