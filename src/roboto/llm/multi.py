"""Gateway multi-provedor: despacha cada chamada para a CONTA certa pelo prefixo do id de modelo.

O id de modelo segue ``<conta>,<modelo>`` (mesma sintaxe do ccr): ``openai,gpt-5`` sai pela conta
``openai``; ``anthropic,claude-sonnet-4.6`` pela conta ``anthropic`` (via Messages API). Um id SEM
prefixo (ex.: ``qwen/qwen3-coder``) cai na **conta default** (OpenRouter) — é o que preserva a
compatibilidade: o roteamento tier→cadeia de ``routing.py`` não muda, só ganha a capacidade de
apontar para outra conta via prefixo.

Só contas **gateway-capable** (API key: OpenRouter/OpenAI/Anthropic) servem aqui; assinatura é plano
de motor e devolve erro claro se referenciada (quem chama cai pro próximo modelo da cadeia).
"""

from __future__ import annotations

import httpx

from roboto.llm import anthropic as anthropic_client
from roboto.llm import openai_compat
from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.llm.providers import (
    DEFAULT_ACCOUNT_ID,
    OPENAI_COMPATIBLE_KINDS,
    ProviderAccount,
    ProviderKind,
)
from roboto.llm.routing import DEFAULT_MODELS, build_routing
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result


def split_model_ref(ref: str, default_account: str) -> tuple[str, str]:
    """Separa ``<conta>,<modelo>`` → (conta, modelo). Sem vírgula = conta default + id inteiro.
    Pura/testável. Espaços ao redor são tolerados (vêm da config digitada à mão)."""
    if "," in ref:
        account_id, _, model = ref.partition(",")
        return account_id.strip(), model.strip()
    return default_account, ref.strip()


class MultiProviderGateway:
    """``RoutableGateway`` sobre N contas. Mantém o roteamento tier→cadeia e, por chamada, resolve
    cada modelo da cadeia para (conta, modelo) e despacha ao cliente do tipo da conta."""

    def __init__(
        self,
        accounts: dict[str, ProviderAccount],
        *,
        default_account: str = DEFAULT_ACCOUNT_ID,
        routing: dict[Tier, tuple[str, ...]] | None = None,
        max_tokens: int = 0,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._accounts = dict(accounts)
        self._default_account = default_account
        self._routing = routing if routing is not None else build_routing()
        self._max_tokens = max_tokens
        self._client = client
        self._timeout = timeout

    def set_routing(self, routing: dict[Tier, tuple[str, ...]]) -> None:
        """Troca o roteamento tier→modelos EM MEMÓRIA (hot-reload do switcher)."""
        self._routing = routing

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
        """Troca o registro de contas EM MEMÓRIA (ao salvar/remover conta pela UI, sem restart)."""
        self._accounts = dict(accounts)

    async def _dispatch(
        self,
        client: httpx.AsyncClient,
        account: ProviderAccount,
        model: str,
        messages: list[ChatMessage],
        tier: Tier,
    ) -> Result[Completion, Error]:
        if account.kind in OPENAI_COMPATIBLE_KINDS:
            return await openai_compat.complete_once(
                client,
                base_url=account.effective_base_url(),
                api_key=account.api_key,
                model=model,
                messages=messages,
                tier=tier,
                max_tokens=self._max_tokens,
            )
        if account.kind is ProviderKind.ANTHROPIC_API:
            return await anthropic_client.complete_once(
                client,
                base_url=account.effective_base_url(),
                api_key=account.api_key,
                model=model,
                messages=messages,
                tier=tier,
                max_tokens=self._max_tokens,
            )
        return Err(
            Error("model", f"conta '{account.id}' ({account.kind}) é de motor, não serve gateway")
        )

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
            for ref in chain:  # primário + fallback do MESMO tier; cai pro próximo em qualquer erro
                account_id, model = split_model_ref(ref, self._default_account)
                account = self._accounts.get(account_id)
                if account is None:
                    last = f"conta '{account_id}' não configurada (modelo '{ref}')"
                    continue
                if not account.enabled_gateway:
                    # capaz mas desligada pelo operador (bloqueada / papel gateway off) OU
                    # incapaz (assinatura): cai pro próximo da cadeia / default (enforcement)
                    why = (
                        "bloqueada ou com o papel gateway desligado"
                        if account.supports_gateway
                        else f"({account.kind}) não serve o gateway HTTP"
                    )
                    last = f"conta '{account_id}' {why}"
                    continue
                result = await self._dispatch(client, account, model, messages, tier)
                if isinstance(result, Ok):
                    return result
                last = result.error.message
        finally:
            if owns:
                await client.aclose()
        return Err(Error("model", f"todos os modelos do tier {tier} falharam: {last}"))
