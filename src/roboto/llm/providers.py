"""Contas de provedor de LLM — o "por onde" cada chamada sai (trilha O / multi-provedor).

Hoje o acesso é um só: OpenRouter via API key (pay-per-token). Para também aceitar **API direta**
(Anthropic/OpenAI) e **assinatura** (Claude Max/Pro, ChatGPT) é preciso um conceito de CONTA — a
credencial + o endereço + o tipo. Dois planos consomem contas:

- **Gateway (HTTP)** — refino/review/chat: só contas com API key (``*_API``/``OPENROUTER``). A
  assinatura NÃO serve o endpoint cru de chat/completions (fora do ToS); logo não é gateway-capable.
- **Motor (CLI agêntico)** — implementação: alimentado por DOIS caminhos. (a) **ccr**
  (claude-code-router): qualquer conta com API key roteável — OpenRouter (agregador) e OpenAI
  direto — entra como ``conta,modelo`` (é como a frota roda Qwen/DeepSeek/GLM/GPT no motor). (b)
  **bypass do ccr**: Anthropic (API direta ou assinatura OAuth) e ChatGPT/Codex (assinatura). Em
  suma: todo provedor com credencial pode alimentar ALGUM motor — não só a assinatura.

Este módulo é **puro** (sem I/O, sem import de ``config``): só o domínio + (de)serialização para o
``app_config`` (fonte única). O id da conta é também o **prefixo** usado no id de modelo
(``conta,modelo``) — a mesma sintaxe que o ccr já respeita, então o roteamento tier→modelo não muda:
um id sem prefixo cai na conta default (OpenRouter), preservando a compatibilidade.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum


class ProviderKind(StrEnum):
    OPENROUTER = "openrouter"  # agregador (API key) — default histórico
    OPENAI_API = "openai_api"  # OpenAI direto (API key), formato OpenAI-compatible
    ANTHROPIC_API = "anthropic_api"  # Anthropic direto (API key), endpoint /v1/messages
    ANTHROPIC_SUBSCRIPTION = "anthropic_subscription"  # Claude Max/Pro via OAuth — SÓ motor
    OPENAI_SUBSCRIPTION = "openai_subscription"  # ChatGPT Plus/Pro via OAuth (Codex) — SÓ motor


# contas que o GATEWAY (HTTP) sabe consumir (têm API key e endpoint de chat)
GATEWAY_KINDS: frozenset[ProviderKind] = frozenset(
    {ProviderKind.OPENROUTER, ProviderKind.OPENAI_API, ProviderKind.ANTHROPIC_API}
)
# contas que servem o MOTOR (CLI agêntico). Dois caminhos (ver docstring do módulo): ccr para as
# de API key roteável (OpenRouter agregador, OpenAI direto) e bypass do ccr para Anthropic
# (API/assinatura) e Codex (assinatura). Ou seja: todo provedor com credencial é motor-capaz.
ENGINE_KINDS: frozenset[ProviderKind] = frozenset(
    {
        ProviderKind.OPENROUTER,
        ProviderKind.OPENAI_API,
        ProviderKind.ANTHROPIC_API,
        ProviderKind.ANTHROPIC_SUBSCRIPTION,
        ProviderKind.OPENAI_SUBSCRIPTION,
    }
)
# contas que falam o formato OpenAI (chat/completions) — OpenRouter é um agregador desse formato
OPENAI_COMPATIBLE_KINDS: frozenset[ProviderKind] = frozenset(
    {ProviderKind.OPENROUTER, ProviderKind.OPENAI_API}
)

DEFAULT_BASE_URLS: dict[ProviderKind, str] = {
    ProviderKind.OPENROUTER: "https://openrouter.ai/api/v1",
    ProviderKind.OPENAI_API: "https://api.openai.com/v1",
    ProviderKind.ANTHROPIC_API: "https://api.anthropic.com",
}

# prefixo/id da conta OpenRouter sintetizada do OPENROUTER_API_KEY (compat — ver compose)
DEFAULT_ACCOUNT_ID = "openrouter"


@dataclass(frozen=True)
class ProviderAccount:
    """Uma conta de provedor: a credencial + o endereço + o tipo.

    ``id`` é o prefixo usado no id de modelo (``<id>,<modelo>``). ``api_key`` vale para as contas de
    API; ``oauth_token`` para assinatura (OAuth do CLI). ``base_url`` vazio cai no default do tipo.
    """

    id: str
    kind: ProviderKind
    label: str = ""
    api_key: str = ""
    oauth_token: str = ""
    # assinatura OAuth (trilha O / #455): o ``oauth_token`` é o access_token EFÊMERO (vence ~8h).
    # Sem guardar o ``refresh_token`` (+ ``expires_at_ms``) o auto-refresh não tem com que renovar →
    # access vence → 401 "OAuth access token has expired" → motor morto até re-login manual. Guardar
    # os dois fecha o laço: o loop renova e grava o novo access de volta no ``oauth_token``.
    refresh_token: str = ""
    expires_at_ms: int = 0  # epoch ms do vencimento do access; 0 = desconhecido
    base_url: str = ""
    # controle do operador (trilha O), por cima da capacidade dura (``supports_*``). Defaults =
    # comportamento histórico (nada bloqueado, todos os papéis capazes habilitados) — retrocompat.
    blocked: bool = False
    use_gateway: bool = True
    use_engine: bool = True

    def effective_base_url(self) -> str:
        return self.base_url or DEFAULT_BASE_URLS.get(self.kind, "")

    @property
    def supports_gateway(self) -> bool:
        """Serve o gateway HTTP (tem API key e endpoint de chat)? Assinatura → False."""
        return self.kind in GATEWAY_KINDS and bool(self.api_key)

    @property
    def supports_engine(self) -> bool:
        """Serve o motor (CLI)? Sim para todo provedor com credencial: API key roteável pelo ccr
        (OpenRouter/OpenAI) ou bypass (Anthropic API/assinatura, Codex). Ver ``ENGINE_KINDS``."""
        return self.kind in ENGINE_KINDS and bool(self.api_key or self.oauth_token)

    @property
    def enabled_gateway(self) -> bool:
        """Capaz de gateway E o operador liberou (não bloqueada, papel ligado). É o que ROTEIA."""
        return self.supports_gateway and not self.blocked and self.use_gateway

    @property
    def enabled_engine(self) -> bool:
        """Capaz de motor E o operador liberou (não bloqueada, papel ligado). É o que ROTEIA."""
        return self.supports_engine and not self.blocked and self.use_engine

    def redacted(self) -> dict[str, object]:
        """Forma pública (p/ a UI/console): NUNCA expõe segredo, só se há credencial."""
        return {
            "id": self.id,
            "kind": self.kind.value,
            "label": self.label,
            "base_url": self.effective_base_url(),
            "has_api_key": bool(self.api_key),
            "has_oauth_token": bool(self.oauth_token),
            # o refresh_token é SEGREDO (renova a assinatura): nunca o valor, só a presença. Sem ele
            # o auto-refresh degrada p/ o comportamento antigo (access vence → precisa re-login).
            "has_refresh_token": bool(self.refresh_token),
            "expires_at_ms": self.expires_at_ms,
            "supports_gateway": self.supports_gateway,
            "supports_engine": self.supports_engine,
            "blocked": self.blocked,
            "use_gateway": self.use_gateway,
            "use_engine": self.use_engine,
            "enabled_gateway": self.enabled_gateway,
            "enabled_engine": self.enabled_engine,
        }


def default_openrouter_account(api_key: str) -> ProviderAccount:
    """Conta sintetizada do ``OPENROUTER_API_KEY`` (compat): o default histórico vira uma conta."""
    return ProviderAccount(
        id=DEFAULT_ACCOUNT_ID,
        kind=ProviderKind.OPENROUTER,
        label="OpenRouter",
        api_key=api_key,
    )


def accounts_from_json(raw: str) -> list[ProviderAccount]:
    """Parseia a lista de contas gravada no ``app_config`` (chave ``PROVIDER_ACCOUNTS``).

    Fail-safe (como ``ccr_models``): JSON inválido → lista vazia; entradas malformadas (sem ``id``
    ou ``kind`` desconhecido) são ignoradas, não derrubam o boot. Não entra a conta default
    (sintetizada em compose a partir do OPENROUTER_API_KEY)."""
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    out: list[ProviderAccount] = []
    valid_kinds = {k.value for k in ProviderKind}
    for item in data:
        if not isinstance(item, dict):
            continue
        account_id = str(item.get("id", "")).strip()
        kind_raw = str(item.get("kind", "")).strip()
        if not account_id or kind_raw not in valid_kinds:
            continue
        out.append(
            ProviderAccount(
                id=account_id,
                kind=ProviderKind(kind_raw),
                label=str(item.get("label", "")),
                api_key=str(item.get("api_key", "")),
                oauth_token=str(item.get("oauth_token", "")),
                # ausente (contas gravadas antes do #455) → "" / 0: o refresh degrada, não quebra
                refresh_token=str(item.get("refresh_token", "")),
                expires_at_ms=int(item["expires_at_ms"])
                if isinstance(item.get("expires_at_ms"), (int, float))
                else 0,
                base_url=str(item.get("base_url", "")),
                # ausente (contas gravadas antes da trilha) → default histórico (retrocompat)
                blocked=bool(item.get("blocked", False)),
                use_gateway=bool(item.get("use_gateway", True)),
                use_engine=bool(item.get("use_engine", True)),
            )
        )
    return out


def accounts_to_json(accounts: Iterable[ProviderAccount]) -> str:
    """Serializa contas para o ``app_config`` (inclui segredo — é o registro cifrado, não a UI)."""
    payload = [
        {
            "id": a.id,
            "kind": a.kind.value,
            "label": a.label,
            "api_key": a.api_key,
            "oauth_token": a.oauth_token,
            "refresh_token": a.refresh_token,
            "expires_at_ms": a.expires_at_ms,
            "base_url": a.base_url,
            "blocked": a.blocked,
            "use_gateway": a.use_gateway,
            "use_engine": a.use_engine,
        }
        for a in accounts
    ]
    return json.dumps(payload, ensure_ascii=False)


def merge_accounts(
    default: ProviderAccount, extras: Iterable[ProviderAccount]
) -> dict[str, ProviderAccount]:
    """Mapa id→conta: a default primeiro, extras sobrepõem por id (um extra pode redefinir a
    OpenRouter default, ex.: trocar a chave). Mantém a ordem determinística."""
    registry: dict[str, ProviderAccount] = {default.id: default}
    for account in extras:
        registry[account.id] = account
    return registry


def with_secret(
    account: ProviderAccount,
    *,
    api_key: str = "",
    oauth_token: str = "",
    refresh_token: str = "",
    expires_at_ms: int = 0,
) -> ProviderAccount:
    """Devolve a conta com a credencial trocada (imutável) — usado ao gravar via UI/OAuth.

    ``refresh_token``/``expires_at_ms`` só sobrepõem se vierem preenchidos (vazio/0 preserva o
    atual): o auto-refresh (#455) só atualiza esses campos quando o login OAuth os trouxe ou quando
    a renovação rotacionou o refresh — nunca os apaga ao salvar só o access."""
    return replace(
        account,
        api_key=api_key or account.api_key,
        oauth_token=oauth_token or account.oauth_token,
        refresh_token=refresh_token or account.refresh_token,
        expires_at_ms=expires_at_ms or account.expires_at_ms,
    )
