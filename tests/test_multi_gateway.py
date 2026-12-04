"""Gateway multi-provedor: despacho por prefixo de conta + fallback (trilha O)."""

from __future__ import annotations

import json

import httpx

from roboto.llm.multi import MultiProviderGateway, split_model_ref
from roboto.llm.port import ChatMessage, Tier
from roboto.llm.providers import (
    DEFAULT_ACCOUNT_ID,
    ProviderAccount,
    ProviderKind,
    default_openrouter_account,
    merge_accounts,
)
from roboto.result import Err, Ok


def test_split_model_ref() -> None:
    assert split_model_ref("openai,gpt-5", DEFAULT_ACCOUNT_ID) == ("openai", "gpt-5")
    assert split_model_ref("qwen/qwen3-coder", DEFAULT_ACCOUNT_ID) == (
        DEFAULT_ACCOUNT_ID,
        "qwen/qwen3-coder",
    )
    assert split_model_ref(" anthropic , claude-x ", "d") == ("anthropic", "claude-x")


def _registry() -> dict[str, ProviderAccount]:
    return merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(id="openai", kind=ProviderKind.OPENAI_API, api_key="oa-key"),
            ProviderAccount(id="anthropic", kind=ProviderKind.ANTHROPIC_API, api_key="an-key"),
            ProviderAccount(
                id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="oauth"
            ),
        ],
    )


def _handler(seen: dict[str, object]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content)
        seen["host"] = request.url.host
        seen["auth"] = request.headers.get("authorization")
        seen["x_api_key"] = request.headers.get("x-api-key")
        seen["model"] = body.get("model")
        seen["temperature"] = body.get("temperature")
        seen["max_tokens"] = body.get("max_tokens")
        if path.endswith("/v1/messages"):  # formato Anthropic
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "resposta-anthropic"}],
                    "model": body["model"],
                    "usage": {"input_tokens": 3, "output_tokens": 4},
                },
            )
        return httpx.Response(  # formato OpenAI (OpenRouter/OpenAI)
            200,
            json={
                "choices": [{"message": {"content": "resposta-openai"}}],
                "model": body["model"],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            },
        )

    return httpx.MockTransport(handle)


def _gateway(
    routing: dict[Tier, tuple[str, ...]], seen: dict[str, object]
) -> MultiProviderGateway:
    client = httpx.AsyncClient(transport=_handler(seen), base_url="http://x")
    return MultiProviderGateway(_registry(), routing=routing, client=client)


async def test_id_sem_prefixo_vai_pra_conta_default_openrouter() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.CHEAP: ("qwen/qwen3-coder",)}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.CHEAP)
    assert isinstance(res, Ok)
    assert res.value.text == "resposta-openai"
    assert seen["host"] == "openrouter.ai"
    assert seen["auth"] == "Bearer or-key"
    assert seen["model"] == "qwen/qwen3-coder"


async def test_prefixo_openai_usa_a_conta_openai() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.FRONTIER: ("openai,gpt-5",)}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.FRONTIER)
    assert isinstance(res, Ok)
    assert seen["host"] == "api.openai.com"
    assert seen["auth"] == "Bearer oa-key"
    assert seen["model"] == "gpt-5"


async def test_prefixo_anthropic_usa_messages_api_com_x_api_key() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.JUDGE: ("anthropic,claude-sonnet-4.6",)}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.JUDGE)
    assert isinstance(res, Ok)
    assert res.value.text == "resposta-anthropic"
    assert seen["host"] == "api.anthropic.com"
    assert seen["x_api_key"] == "an-key"  # Anthropic usa x-api-key, não Bearer
    assert seen["temperature"] == 0  # juiz determinístico também no Anthropic
    assert seen["max_tokens"] == 8192  # Messages API exige max_tokens (default)


async def test_conta_inexistente_cai_pro_fallback() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.CHEAP: ("fantasma,x", "openai,gpt-5")}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.CHEAP)
    assert isinstance(res, Ok)
    assert seen["model"] == "gpt-5"  # pulou a conta inexistente


async def test_assinatura_no_gateway_nao_e_capaz_cai_pro_fallback() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.FRONTIER: ("max,claude", "qwen/qwen3-coder")}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.FRONTIER)
    assert isinstance(res, Ok)
    assert seen["host"] == "openrouter.ai"  # assinatura não serve gateway → usou o fallback


async def test_conta_bloqueada_cai_pro_fallback() -> None:
    seen: dict[str, object] = {}
    registry = merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(
                id="openai", kind=ProviderKind.OPENAI_API, api_key="oa-key", blocked=True
            )
        ],
    )
    client = httpx.AsyncClient(transport=_handler(seen), base_url="http://x")
    gw = MultiProviderGateway(
        registry, routing={Tier.CHEAP: ("openai,gpt-5", "qwen/qwen3-coder")}, client=client
    )
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.CHEAP)
    assert isinstance(res, Ok)
    assert seen["host"] == "openrouter.ai"  # conta bloqueada pulada → fallback default


async def test_papel_gateway_desligado_cai_pro_fallback() -> None:
    seen: dict[str, object] = {}
    registry = merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(
                id="openai", kind=ProviderKind.OPENAI_API, api_key="oa-key", use_gateway=False
            )
        ],
    )
    client = httpx.AsyncClient(transport=_handler(seen), base_url="http://x")
    gw = MultiProviderGateway(
        registry, routing={Tier.CHEAP: ("openai,gpt-5", "qwen/qwen3-coder")}, client=client
    )
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.CHEAP)
    assert isinstance(res, Ok)
    assert seen["host"] == "openrouter.ai"  # papel gateway off → não roteou p/ openai


async def test_todos_falham_devolve_err() -> None:
    seen: dict[str, object] = {}
    gw = _gateway({Tier.CHEAP: ("fantasma,x", "max,y")}, seen)
    res = await gw.complete([ChatMessage(role="user", content="oi")], Tier.CHEAP)
    assert isinstance(res, Err)
    assert "falharam" in res.error.message
