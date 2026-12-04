"""Catálogo de modelos AO VIVO por provedor (trilha O): a tela "Contas e modelos" sugere a lista
REAL que cada provedor publica, não uma lista curada minúscula. O id do modelo continua texto livre
(id desconhecido ainda é digitável) — o catálogo é só um atalho mais completo.

Este módulo é **puro** no miolo (monta URL+headers e parseia a resposta, testável sem rede) e
recebe o I/O injetado: ``fetch_models`` leva um ``get`` assíncrono (url, headers) → (status, json).
Best-effort por design: endpoint fora do ar / corpo estranho / exceção → lista vazia, nunca levanta.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

# Endpoints públicos de listagem de modelos de cada provedor.
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"  # PÚBLICO — não exige auth
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"  # exige x-api-key (conta API key)
OPENAI_MODELS_URL = "https://api.openai.com/v1/models"  # exige Authorization: Bearer

# versão da API Anthropic exigida no header (contrato estável do provedor).
_ANTHROPIC_VERSION = "2023-06-01"

# getter de I/O injetado: (url, headers) → (status_http, corpo_json). O chamador decide o transporte
# (httpx em produção, fake nos testes) — este módulo nunca toca a rede diretamente.
HttpGetter = Callable[[str, dict[str, str]], Awaitable[tuple[int, dict[str, object]]]]


def parse_models(slug: str, data: dict[str, object]) -> list[str]:
    """Extrai os ids de modelo do corpo de ``/models``. OpenRouter/OpenAI/Anthropic expõem a
    lista em ``data["data"][*]["id"]``. Ordena + deduplica; corpo ruim → [] (nunca levanta)."""
    _ = slug  # a forma é a mesma pros três hoje; o slug fica no contrato p/ divergir no futuro
    items = data.get("data")
    if not isinstance(items, list):
        return []
    ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if isinstance(model_id, str) and model_id.strip():
            ids.add(model_id.strip())
    return sorted(ids)


def _url_and_headers(slug: str, api_key: str) -> tuple[str, dict[str, str]] | None:
    """Monta URL + headers de auth por provedor. ``None`` = provedor que exige chave e não tem uma
    (Anthropic/OpenAI sem key) → o chamador pula. OpenRouter dispensa auth (chave é opcional)."""
    if slug == "openrouter":
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return OPENROUTER_MODELS_URL, headers
    if slug == "anthropic":
        if not api_key:
            return None
        return ANTHROPIC_MODELS_URL, {
            "x-api-key": api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }
    if slug == "openai":
        if not api_key:
            return None
        return OPENAI_MODELS_URL, {"Authorization": f"Bearer {api_key}"}
    return None


async def fetch_models(slug: str, *, get: HttpGetter, api_key: str = "") -> list[str]:
    """Busca e parseia a lista de modelos do provedor ``slug``. Best-effort: provedor que exige
    chave sem chave, não-200, corpo ruim ou exceção → []. Um provedor nunca derruba os outros."""
    target = _url_and_headers(slug, api_key)
    if target is None:
        return []
    url, headers = target
    try:
        status, body = await get(url, headers)
    except Exception:  # noqa: BLE001 — best-effort: qualquer falha de rede/transporte vira []
        return []
    if status != 200 or not isinstance(body, dict):
        return []
    return parse_models(slug, body)
