"""Gateway real sobre OpenRouter (substrato de modelos — I/L).

Mapeia tier -> modelo (chinês barato / judge / Claude frontier); pinável por medição (D16).
Não é exercitado no CI (precisa de chave); é validado por mypy/ruff e por smoke manual com token.
"""

from __future__ import annotations

import httpx

from roboto.llm.openai_compat import complete_once
from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.llm.routing import DEFAULT_MODELS, build_routing
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result


class OpenRouterGateway:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://openrouter.ai/api/v1",
        # roteamento tier → CADEIA de modelos (primário + fallback). Precede `models` (compat).
        routing: dict[Tier, tuple[str, ...]] | None = None,
        models: dict[Tier, str] | None = None,  # compat: 1 modelo por tier (vira cadeia de 1)
        # teto de saída por chamada (L/K): reduz a RESERVA upfront da OpenRouter (evita 402
        # "would exceed your available credit" em request grande). 0 = sem cap (default do modelo).
        max_tokens: int = 0,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._max_tokens = max_tokens
        if routing is not None:
            self._routing = routing
        elif models is not None:
            self._routing = {t: (m,) for t, m in models.items()}
        else:
            self._routing = build_routing()
        self._client = client
        self._timeout = timeout

    def set_routing(self, routing: dict[Tier, tuple[str, ...]]) -> None:
        """Troca o roteamento tier→modelos EM MEMÓRIA (hot-reload do switcher). A próxima chamada a
        complete() já usa os novos modelos — sem restart."""
        self._routing = routing

    async def complete(
        self, messages: list[ChatMessage], tier: Tier
    ) -> Result[Completion, Error]:
        chain = self._routing.get(tier) or (DEFAULT_MODELS[tier],)
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        last = ""
        try:
            for model in chain:  # tenta o primário; cai pro fallback do MESMO tier se der erro (I)
                result = await complete_once(
                    client,
                    base_url=self._base,
                    api_key=self._key,
                    model=model,
                    messages=messages,
                    tier=tier,
                    max_tokens=self._max_tokens,
                )
                if isinstance(result, Ok):
                    return result
                last = result.error.message
        finally:
            if owns:
                await client.aclose()
        return Err(Error("model", f"openrouter: todos os modelos do tier {tier} falharam: {last}"))
