"""Chamada única ao Anthropic Messages API (``/v1/messages``) — provider DIRETO (API key).

Diferente do formato OpenAI: header ``x-api-key`` + ``anthropic-version``, mensagens ``system`` vão
num campo separado (não como role), e ``max_tokens`` é OBRIGATÓRIO. Usado pelo gateway
multi-provedor quando a conta é ``anthropic_api``. Assinatura (Max/Pro) é plano de motor, não aqui.
Não é exercitado no CI (precisa de chave); validado por mypy/ruff e por MockTransport nos testes.
"""

from __future__ import annotations

import httpx

from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

ANTHROPIC_VERSION = "2023-06-01"
# o Messages API exige max_tokens; sem cap de config usamos um teto generoso (não limita de fato).
_DEFAULT_MAX_TOKENS = 8192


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
    """Uma chamada a ``{base_url}/v1/messages``. Erro HTTP → ``Err`` (fallback fica com quem chama).
    Extrai as mensagens ``system`` para o campo próprio do Anthropic; juiz é determinístico."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns = [
        {"role": m.role, "content": m.content} for m in messages if m.role in ("user", "assistant")
    ]
    payload: dict[str, object] = {
        "model": model,
        "max_tokens": max_tokens or _DEFAULT_MAX_TOKENS,
        "messages": turns,
    }
    if system:
        payload["system"] = system
    if tier is Tier.JUDGE:
        payload["temperature"] = 0
    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}/v1/messages", json=payload, headers=headers
        )
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPError as exc:
        return Err(Error("model", f"{model}: {exc}"))
    # content é uma lista de blocos; concatena os de texto (ignora tool_use etc.)
    blocks = data.get("content", []) or []
    text = "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
    usage = data.get("usage", {})
    return Ok(
        Completion(
            text=text,
            model=str(data.get("model", model)),
            tokens_in=int(usage.get("input_tokens", 0)),
            tokens_out=int(usage.get("output_tokens", 0)),
        )
    )
