"""Chamada única (single-shot) ao formato OpenAI chat/completions — reusada pelo OpenRouter e pelo
gateway multi-provedor (um provider OpenAI-compatible é só base_url + key diferentes).

Isola a forma do payload/headers/parse num lugar só: a cadeia de fallback e o despacho por conta
ficam em quem chama. Não é exercitado no CI (precisa de rede/chave); validado por mypy/ruff e por
``httpx.MockTransport`` nos testes de roteamento.
"""

from __future__ import annotations

import httpx

from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result


async def complete_once(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[ChatMessage],
    tier: Tier,
    max_tokens: int = 0,
) -> Result[Completion, Error]:
    """Uma chamada a ``{base_url}/chat/completions``. Erro HTTP → ``Err`` (quem chama cai pro
    próximo modelo da cadeia). Juiz é determinístico (temp=0); cap opcional de saída (evita 402)."""
    payload: dict[str, object] = {
        "model": model,
        "messages": [{"role": m.role, "content": m.content} for m in messages],
    }
    # Juiz DETERMINÍSTICO: sem temperatura o provider amostra e o MESMO diff dá vereditos
    # diferentes (PoC). temp=0 fixa. Geradores (impl/chat) ficam no default do modelo.
    if tier is Tier.JUDGE:
        payload["temperature"] = 0
    if max_tokens:  # cap da reserva upfront (evita 402 em request grande)
        payload["max_tokens"] = max_tokens
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}/chat/completions", json=payload, headers=headers
        )
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPError as exc:
        return Err(Error("model", f"{model}: {exc}"))
    text = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    return Ok(
        Completion(
            text=str(text),
            model=str(data.get("model", model)),
            tokens_in=int(usage.get("prompt_tokens", 0)),
            tokens_out=int(usage.get("completion_tokens", 0)),
        )
    )
