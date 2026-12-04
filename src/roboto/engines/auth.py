"""Resolve a AUTENTICAÇÃO do motor por-run a partir do id de modelo (multi-provedor, trilha O).

Dois namespaces NÃO se misturam no id de modelo:
- **ccr** (claude-code-router): o motor hoje recebe ``provider,model`` que o ccr roteia (ex.:
  ``openrouter,qwen/qwen3-coder``). Isso continua passando direto (sem bypass).
- **conta de motor** (assinatura/API direta Anthropic): opt-in por um prefixo que é o ``id`` de uma
  ``ProviderAccount`` engine-capable. O ccr não conhece esse id → interceptamos ANTES: desligamos o
  ccr (tiramos ``ANTHROPIC_BASE_URL``) e setamos a credencial da conta, passando o modelo "pelado".

Puro e sem I/O: devolve o modelo efetivo + as vars de ambiente a DEFINIR/REMOVER no processo do
motor. Quem aplica (``ClaudeCodeEngine``) fica com o I/O; a decisão é testável sem o SDK vivo.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from roboto.llm.providers import ProviderAccount, ProviderKind

# Env consumidas pelo Claude Code / Agent SDK. OAuth de assinatura (Max/Pro) via `claude
# setup-token` → CLAUDE_CODE_OAUTH_TOKEN. Para usar a assinatura/API direta é preciso sair do ccr
# (ANTHROPIC_BASE_URL) nem com uma chave custom — por isso o unset.
OAUTH_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
API_KEY_ENV = "ANTHROPIC_API_KEY"
_CCR_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")

# contas que o motor Claude Code sabe usar via bypass do ccr (as de OpenAI/Codex são de outro motor)
_CLAUDE_ENGINE_KINDS = frozenset({ProviderKind.ANTHROPIC_SUBSCRIPTION, ProviderKind.ANTHROPIC_API})


@dataclass(frozen=True)
class EngineAuth:
    """Como autenticar UM run do motor: o modelo efetivo + mutações de ambiente.

    ``env_set`` são vars a definir; ``env_unset`` a remover (desligar o ccr). Quando ``account_id``
    é vazio é o caminho legado (ccr/env herdado) — nenhuma mutação, modelo passa como veio."""

    model: str
    env_set: dict[str, str] = field(default_factory=dict)
    env_unset: tuple[str, ...] = ()
    account_id: str = ""
    via_subscription: bool = False


def bypasses_ccr(model_ref: str, accounts: dict[str, ProviderAccount]) -> bool:
    """O ``model_ref`` usa uma conta de motor (assinatura/API direta) → NÃO passa pelo ccr.

    Usado pelo guard de modelo (``pin_or_fallback``): um id como ``max,sonnet`` nunca estará na
    lista de modelos do ccr (é OAuth/bypass), então o guard do ccr NÃO se aplica — senão ele cairia
    pro default do ccr achando que o modelo é inválido (o run iria pro provedor errado, mudo)."""
    return bool(resolve_engine_auth(model_ref, accounts).account_id)


def resolve_engine_auth(
    model_ref: str, accounts: dict[str, ProviderAccount]
) -> EngineAuth:
    """Decide a auth do motor para ``model_ref``.

    Só intercepta quando o prefixo (``<id>,<modelo>``) bate com uma conta de motor Anthropic
    configurada e com credencial. Caso contrário (sem vírgula, prefixo de provider do ccr, conta
    inexistente ou sem credencial) devolve o ref intacto — comportamento legado (ccr)."""
    if "," not in model_ref:
        return EngineAuth(model=model_ref)
    prefix, _, model = model_ref.partition(",")
    account = accounts.get(prefix.strip())
    # ``enabled_engine`` (não ``supports_engine``): conta bloqueada ou com o papel motor desligado
    # pelo operador cai no caminho legado (ccr/default) — enforcement duro (trilha O).
    if account is None or account.kind not in _CLAUDE_ENGINE_KINDS or not account.enabled_engine:
        return EngineAuth(model=model_ref)  # passa pro ccr como está

    bare_model = model.strip()
    if account.kind is ProviderKind.ANTHROPIC_SUBSCRIPTION:
        return EngineAuth(
            model=bare_model,
            env_set={OAUTH_TOKEN_ENV: account.oauth_token},
            env_unset=(*_CCR_ENV, API_KEY_ENV),  # OAuth manda; tira ccr e chave custom
            account_id=account.id,
            via_subscription=True,
        )
    # ANTHROPIC_API: chave direta, sem ccr
    return EngineAuth(
        model=bare_model,
        env_set={API_KEY_ENV: account.api_key},
        env_unset=_CCR_ENV,
        account_id=account.id,
    )
