"""Helper compartilhado de backoff/retry (RNF7 rate-limit) dos clients SaaS de issue.

Os três clients HTTP reais (``JiraHttpClient``/``MondayHttpClient``/``TrelloHttpClient``) falam com
APIs externas sujeitas a rate-limit (HTTP 429) e a falhas transitórias de servidor (5xx). Este
módulo oferece um único ponto de retry, injetável e testável, para TODOS eles — mantendo o padrão de
erro como VALOR (nunca exceção para fluxo de controle): o helper só retenta os status transitórios e
devolve a resposta (ou a última resposta de erro) para o chamador mapear com ``raise_for_status()``
dentro do seu ``except httpx.HTTPError`` já existente.

Design:
- **O que retenta**: HTTP 429 (rate-limit) e 5xx transitórios (502/503/504). Qualquer outro status —
  inclusive 4xx (400/401/403/404) — NÃO é retentado: é erro real e volta para o chamador na hora.
- **Retry-After**: se a resposta de 429/5xx trouxer o header ``Retry-After`` (em segundos), ele é
  honrado como o tempo de espera; senão, backoff exponencial ``0.5s, 1s, 2s…`` com teto.
- **Tentativas**: no máximo ``_MAX_ATTEMPTS`` tentativas (1 original + retries). Esgotado, devolve a
  ÚLTIMA resposta (status de erro) para o chamador materializar o ``Err`` via ``raise_for_status``.
- **Sleep injetável**: o helper dorme via um ``sleep: Callable[[float], Awaitable[None]]`` que os
  clients defaultam para ``asyncio.sleep`` e os testes trocam por um no-op — assim o tier-1 nunca
  dorme de verdade nem toca a rede.
- **Transparência no sucesso**: numa resposta 200 de primeira, o thunk é chamado UMA vez e a
  resposta volta intacta — o shape do caminho feliz é idêntico ao de antes (os testes passam).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

# status transitórios que VALE retentar (os demais, inclusive 4xx != 429, são erro real do caller).
_RETRYABLE_STATUS: frozenset[int] = frozenset({429, 502, 503, 504})

# teto de tentativas (1 original + retries) e teto do backoff exponencial (segundos).
_MAX_ATTEMPTS = 4
_BASE_BACKOFF = 0.5
_MAX_BACKOFF = 8.0

# assinatura do "dorminhoco" injetável: default ``asyncio.sleep``, no-op nos testes.
SleepFn = Callable[[float], Awaitable[None]]


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    """Lê o header ``Retry-After`` (em segundos) da resposta. ``None`` se ausente/inválido — aí o
    chamador cai no backoff exponencial. Só o formato em segundos é suportado (data HTTP é rara
    nessas APIs; degrada gracioso para ``None``)."""
    raw = resp.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _backoff_seconds(attempt: int) -> float:
    """Backoff exponencial com teto para a espera ``attempt`` (0-based): 0.5, 1, 2, 4… ≤ teto."""
    candidate: float = _BASE_BACKOFF * (2**attempt)
    return min(candidate, _MAX_BACKOFF)


async def request_with_retry(
    do_request: Callable[[], Awaitable[httpx.Response]],
    *,
    sleep: SleepFn = asyncio.sleep,
    max_attempts: int = _MAX_ATTEMPTS,
) -> httpx.Response:
    """Executa ``do_request`` com retry em 429/5xx transitórios (RNF7).

    Retenta enquanto o status for retentável E ainda houver tentativas; espera ``Retry-After``
    quando presente, senão backoff exponencial com teto. Em erro de rede (``httpx.HTTPError``
    levantado pelo thunk, ex.: timeout/conexão), NÃO engole: deixa propagar para o ``except`` do
    chamador (que mapeia para ``Err``) — igual ao comportamento atual. Na exaustão, devolve a última
    resposta de erro (status preservado) para o chamador materializar o ``Err`` via
    ``raise_for_status``."""
    last: httpx.Response = await do_request()
    attempt = 0
    while last.status_code in _RETRYABLE_STATUS and attempt < max_attempts - 1:
        wait = _retry_after_seconds(last)
        if wait is None:
            wait = _backoff_seconds(attempt)
        await sleep(wait)
        attempt += 1
        last = await do_request()
    return last
