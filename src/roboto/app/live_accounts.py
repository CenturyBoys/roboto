"""Contas de provedor ao vivo (multi-provedor, trilha O): CRUD + hot-reload sem restart.

Fonte única = ``app_config`` (chave ``PROVIDER_ACCOUNTS``, JSON). A conta OpenRouter **default** NÃO
é persistida aqui: ela é sintetizada do ``OPENROUTER_API_KEY`` (config) — editá-la é mexer naquela
chave, não numa conta extra. Toda troca persiste e aplica EM MEMÓRIA, propagando para os *sinks*
(gateway + motores), igual ao ``LiveModels``. Determinístico e testável: sem I/O além do ``store``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from roboto.llm.providers import (
    DEFAULT_ACCOUNT_ID,
    ProviderAccount,
    ProviderKind,
    accounts_to_json,
    with_secret,
)
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

# token OAuth de assinatura Claude (sk-ant-oat…). Usado p/ sanitizar um paste bagunçado.
_OAT_RE = re.compile(r"sk-ant-oat\d*-[A-Za-z0-9_-]+")


def sanitize_oauth_token(raw: str) -> str:
    """Extrai o token OAuth LIMPO de um paste bagunçado. O operador às vezes cola o
    ``credentials.json`` inteiro (ou o token grudado com ``","refreshToken":"…``) — se a gente
    guardasse isso cru, o ``CLAUDE_CODE_OAUTH_TOKEN`` quebraria ("Not logged in") e só o banco
    consertaria. Aqui: se houver um ``sk-ant-oat…``, devolve SÓ ele; senão, o valor trimado (sem
    aspas). Tokens de outro formato (ex.: ChatGPT) passam trimados — sem regressão."""
    s = raw.strip().strip('"').strip()
    m = _OAT_RE.search(s)
    return m.group(0) if m else s


def _coerce_bool(raw: str, default: bool) -> bool:
    """Toggle vindo da UI (o route coage tudo p/ str): "true"/"1" → True, "false"/"0" → False.
    Vazio/ausente preserva o ``default`` (= valor atual da conta)."""
    v = raw.strip().lower()
    if not v:
        return default
    return v in ("true", "1", "yes", "on")


def _coerce_int(raw: str) -> int:
    """epoch-ms do vencimento (#455) vindo da UI/console como str. Vazio/inválido → 0 (desconhecido:
    o with_secret preserva o atual; o auto-refresh trata 0 como 'pode vencer' → tenta renovar)."""
    try:
        return int(raw.strip() or 0)
    except ValueError:
        return 0


class AccountSink(Protocol):
    """Quem precisa saber do registro de contas atualizado (gateway, motores)."""

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None: ...


class LiveAccounts:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        accounts: dict[str, ProviderAccount],
        sinks: list[AccountSink],
        *,
        default_id: str = DEFAULT_ACCOUNT_ID,
    ) -> None:
        self._store = store
        self._now = now
        self._accounts = dict(accounts)
        self._sinks = sinks
        self._default_id = default_id

    def snapshot(self) -> list[dict[str, object]]:
        """Contas em forma pública (sem segredo) p/ a UI — a default primeiro."""
        ordered = sorted(self._accounts.values(), key=lambda a: a.id != self._default_id)
        return [a.redacted() for a in ordered]

    def get(self, account_id: str) -> ProviderAccount | None:
        return self._accounts.get(account_id)

    def engine_subscription(self) -> ProviderAccount | None:
        """Primeira conta de ASSINATURA Anthropic (p/ o auto-refresh sincronizar o oauth)."""
        for acc in self._accounts.values():
            if acc.kind is ProviderKind.ANTHROPIC_SUBSCRIPTION:
                return acc
        return None

    def _extras(self) -> list[ProviderAccount]:
        """Contas a persistir: todas menos a default (que vem do OPENROUTER_API_KEY)."""
        return [a for a in self._accounts.values() if a.id != self._default_id]

    async def _persist_and_reload(self) -> None:
        await self._store.set_app_config(
            {"PROVIDER_ACCOUNTS": accounts_to_json(self._extras())}, self._now()
        )
        for sink in self._sinks:
            sink.set_accounts(dict(self._accounts))

    async def save(self, spec: dict[str, str]) -> Result[list[dict[str, object]], Error]:
        """Cria/atualiza uma conta. Segredo ausente no spec PRESERVA o atual (a UI manda redacted).
        A conta default só pode ter a credencial trocada via OPENROUTER_API_KEY, não aqui."""
        account_id = spec.get("id", "").strip()
        kind_raw = spec.get("kind", "").strip()
        if not account_id:
            return Err(Error("config", "conta sem id"))
        if account_id == self._default_id:
            return Err(Error("config", "conta default: edite via OPENROUTER_API_KEY, não aqui"))
        valid_kinds = {k.value for k in ProviderKind}
        if kind_raw not in valid_kinds:
            return Err(Error("config", f"kind inválido: {kind_raw!r}"))

        existing = self._accounts.get(account_id)
        base = existing or ProviderAccount(id=account_id, kind=ProviderKind(kind_raw))
        updated = ProviderAccount(
            id=account_id,
            kind=ProviderKind(kind_raw),
            label=spec.get("label", base.label),
            base_url=spec.get("base_url", base.base_url),
            api_key=base.api_key,
            oauth_token=base.oauth_token,
            refresh_token=base.refresh_token,
            expires_at_ms=base.expires_at_ms,
            # controle do operador: campo ausente no spec PRESERVA o atual (toggles independentes)
            blocked=_coerce_bool(spec.get("blocked", ""), base.blocked),
            use_gateway=_coerce_bool(spec.get("use_gateway", ""), base.use_gateway),
            use_engine=_coerce_bool(spec.get("use_engine", ""), base.use_engine),
        )
        # credencial nova só sobrepõe se veio preenchida (redacted da UI não apaga o segredo). Os
        # campos de refresh (#455) acompanham o oauth: o login OAuth os traz; o auto-refresh grava o
        # access RENOVADO (+ refresh rotacionado + novo expires) de volta — ausentes preservam.
        updated = with_secret(
            updated,
            api_key=spec.get("api_key", "").strip(),
            oauth_token=sanitize_oauth_token(spec.get("oauth_token", "")),
            refresh_token=spec.get("refresh_token", "").strip(),
            expires_at_ms=_coerce_int(spec.get("expires_at_ms", "")),
        )
        self._accounts[account_id] = updated
        await self._persist_and_reload()
        return Ok(self.snapshot())

    async def delete(self, account_id: str) -> Result[list[dict[str, object]], Error]:
        if account_id == self._default_id:
            return Err(Error("config", "não dá p/ remover a conta default (OpenRouter)"))
        if account_id not in self._accounts:
            return Err(Error("config", f"conta '{account_id}' não existe"))
        del self._accounts[account_id]
        await self._persist_and_reload()
        return Ok(self.snapshot())
