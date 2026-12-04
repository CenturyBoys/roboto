"""Catálogo de modelos ao vivo (trilha O): parse puro das três formas de corpo + fetch best-effort
com um ``get`` fake (200 ok / não-200 / exceção)."""

from __future__ import annotations

from roboto.app.model_catalog import (
    ANTHROPIC_MODELS_URL,
    OPENAI_MODELS_URL,
    OPENROUTER_MODELS_URL,
    fetch_models,
    parse_models,
)


def test_parse_openrouter_extrai_ids_ordenados_e_dedup() -> None:
    raw = [{"id": "z-ai/glm-4.6"}, {"id": "qwen/qwen3-coder"}, {"id": "qwen/qwen3-coder"}]
    assert parse_models("openrouter", {"data": raw}) == ["qwen/qwen3-coder", "z-ai/glm-4.6"]


def test_parse_anthropic_shape() -> None:
    body = {"data": [{"id": "claude-opus-4-8", "type": "model"}, {"id": "claude-haiku-4-5"}]}
    assert parse_models("anthropic", body) == ["claude-haiku-4-5", "claude-opus-4-8"]


def test_parse_openai_shape() -> None:
    body = {"data": [{"id": "gpt-5"}, {"id": "o4-mini"}]}
    assert parse_models("openai", body) == ["gpt-5", "o4-mini"]


def test_parse_corpo_malformado_retorna_vazio() -> None:
    assert parse_models("openrouter", {}) == []
    assert parse_models("openrouter", {"data": "nope"}) == []  # type: ignore[dict-item]
    assert parse_models("openrouter", {"data": [1, {"no_id": 1}, {"id": ""}]}) == []


async def test_fetch_openrouter_usa_url_publica_e_bearer_quando_ha_chave() -> None:
    seen: dict[str, object] = {}

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        seen["url"] = url
        seen["headers"] = headers
        return 200, {"data": [{"id": "qwen/qwen3-coder"}]}

    models = await fetch_models("openrouter", get=fake_get, api_key="sk-or-xyz")
    assert models == ["qwen/qwen3-coder"]
    assert seen["url"] == OPENROUTER_MODELS_URL
    assert seen["headers"] == {"Authorization": "Bearer sk-or-xyz"}


async def test_fetch_openrouter_sem_chave_vai_sem_auth() -> None:
    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        assert headers == {}  # público: sem Authorization
        return 200, {"data": [{"id": "openai/gpt-5"}]}

    assert await fetch_models("openrouter", get=fake_get) == ["openai/gpt-5"]


async def test_fetch_anthropic_monta_x_api_key_e_version() -> None:
    seen: dict[str, object] = {}

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        seen["url"] = url
        seen["headers"] = headers
        return 200, {"data": [{"id": "claude-opus-4-8"}]}

    models = await fetch_models("anthropic", get=fake_get, api_key="sk-ant-123")
    assert models == ["claude-opus-4-8"]
    assert seen["url"] == ANTHROPIC_MODELS_URL
    assert seen["headers"] == {"x-api-key": "sk-ant-123", "anthropic-version": "2023-06-01"}


async def test_fetch_openai_monta_bearer() -> None:
    seen: dict[str, object] = {}

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        seen["url"] = url
        seen["headers"] = headers
        return 200, {"data": [{"id": "gpt-5"}]}

    assert await fetch_models("openai", get=fake_get, api_key="sk-123") == ["gpt-5"]
    assert seen["url"] == OPENAI_MODELS_URL
    assert seen["headers"] == {"Authorization": "Bearer sk-123"}


async def test_fetch_anthropic_openai_sem_chave_retorna_vazio_sem_tocar_rede() -> None:
    async def never(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        raise AssertionError("não deveria buscar sem chave")

    assert await fetch_models("anthropic", get=never) == []
    assert await fetch_models("openai", get=never) == []


async def test_fetch_nao_200_retorna_vazio() -> None:
    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        return 503, {"data": [{"id": "x"}]}

    assert await fetch_models("openrouter", get=fake_get) == []


async def test_fetch_excecao_retorna_vazio() -> None:
    async def boom(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        raise RuntimeError("rede fora do ar")

    assert await fetch_models("openrouter", get=boom) == []
