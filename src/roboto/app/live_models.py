"""Troca de modelo por ETAPA sem restart (switcher ao vivo).

Fonte única continua o ``app_config`` (trilha O): cada troca PERSISTE lá. O efeito é aplicado EM
MEMÓRIA para não derrubar runs:
- tiers do gateway (cheap/judge/frontier) → ``gateway.set_routing`` (consultado por chamada);
- motores (impl/refino) → ``engine.set_model`` (lido por run);
- STRONG → ``os.environ`` (lido por chamada em ``run_pr_cycle``).

JEV é lido por um decisor construído 1x no boot → a troca persiste e vale no **próximo restart**
(sinalizado ao operador). Determinístico e testável: sem I/O além do ``store`` injetado.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from roboto.engines.auth import bypasses_ccr, resolve_engine_auth
from roboto.engines.port import CodingEngine
from roboto.llm.port import RoutableGateway, Tier
from roboto.llm.providers import ProviderAccount, ProviderKind
from roboto.llm.routing import DEFAULT_MODELS, build_routing
from roboto.orchestrator.store import Store


class SwitchableEngine(CodingEngine, Protocol):
    """Motor (CodingEngine) cujo modelo/contas trocam a quente (switcher + sink de contas). Claude
    Code e Codex atendem — por isso o boot pode registrar qualquer um dos dois."""

    def set_model(self, model: str) -> None: ...

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None: ...


@dataclass(frozen=True)
class Stage:
    """Uma etapa do pipeline e a chave de config que controla seu modelo."""

    key: str
    label: str
    default: str  # default efetivo quando o override é vazio ("" = default do motor/ccr)
    live: bool  # aplica sem restart? (JEV = False — decisor construído no boot)
    # plano que consome a etapa (multi-provedor, trilha O): "gateway" (HTTP: refino/review/chat/jev)
    # ou "engine" (motor CLI: impl/refine/strong). Assinatura só serve "engine" — a UI valida.
    scope: str


# ordem = ordem de exibição no cockpit
_GW, _ENG = "gateway", "engine"
STAGES: tuple[Stage, ...] = (
    Stage("CHEAP_MODEL", "Breakdown / refino / chat", DEFAULT_MODELS[Tier.CHEAP], True, _GW),
    Stage("JUDGE_MODEL", "Review de PR / juiz do DoR", DEFAULT_MODELS[Tier.JUDGE], True, _GW),
    Stage("FRONTIER_MODEL", "Geração forte (frontier)", DEFAULT_MODELS[Tier.FRONTIER], True, _GW),
    Stage("REFINE_MODEL", "Refino engine-scoped (motor lê o repo)", "", True, _ENG),
    Stage("ROBOTO_ENGINE_MODEL", "Implementação (motor de código)", "", True, _ENG),
    Stage("ROBOTO_STRONG_MODEL", "Tier forte / resgate ao travar", "", True, _ENG),
    Stage("JEV_MODEL", "Decisor degrau-2 (criticidade da pesquisa)", "", False, _GW),
)
_KEYS: frozenset[str] = frozenset(s.key for s in STAGES)


class LiveModels:
    """Aplica trocas de modelo por etapa sem restart e expõe o estado atual ao cockpit."""

    def __init__(
        self,
        store: Store,
        gateway: RoutableGateway,
        now: Callable[[], datetime],
        values: dict[str, str],
        accounts: dict[str, ProviderAccount] | None = None,
    ) -> None:
        self._store = store
        self._gateway = gateway
        self._now = now
        self._values: dict[str, str] = {s.key: values.get(s.key, "") for s in STAGES}
        self._engines: dict[str, SwitchableEngine] = {}  # "impl"/"refine" (registrados no boot)
        # contas de provedor (multi-provedor, trilha O): base do roteamento visível + da validação.
        # LiveModels é um AccountSink (``set_accounts``) → acompanha o hot-reload das contas.
        self._accounts: dict[str, ProviderAccount] = dict(accounts or {})

    def register_engine(self, role: str, engine: SwitchableEngine) -> None:
        """Liga um motor (``impl``/``refine``) ao switcher — chamado após o boot construí-lo."""
        self._engines[role] = engine

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
        """Sink de contas (AccountSink): o registro de contas trocou a quente → o roteamento
        visível e a validação dos modelos de motor passam a refletir as contas novas."""
        self._accounts = dict(accounts)

    def _engine_accounts(self) -> list[dict[str, object]]:
        """Contas CAPAZES de motor (p/ o dropdown do card): id + label + kind. Enabled_engine =
        não bloqueada, papel motor ligado e com credencial — é o que de fato ROTEIA pra conta."""
        out: list[dict[str, object]] = []
        for acc in self._accounts.values():
            if acc.enabled_engine:
                out.append({"id": acc.id, "label": acc.label or acc.id, "kind": acc.kind.value})
        return out

    def _routing_label(self, value: str) -> str:
        """Texto humano de PARA ONDE um modelo de etapa-de-motor vai rotear (determinístico):
        ``"max (assinatura Claude) · sonnet"`` quando resolve numa conta de motor; caso contrário
        (sem vírgula, prefixo que não é conta de motor, ou modelo vazio após a vírgula) cai no
        ``"OpenRouter (gateway)"``. Mesma lógica de ``resolve_engine_auth``/``bypasses_ccr``."""
        if not value.strip():
            return "default do motor (gateway)"
        if not bypasses_ccr(value, self._accounts):
            return "OpenRouter (gateway)"
        auth = resolve_engine_auth(value, self._accounts)
        acc = self._accounts.get(auth.account_id)
        label = (acc.label or acc.id) if acc is not None else auth.account_id
        tipo = "assinatura Claude" if auth.via_subscription else "API direta"
        return f"{label} ({tipo}) · {auth.model}"

    def validate(self, updates: dict[str, str]) -> str | None:
        """Valida as trocas ANTES de aplicar (card à prova de erro, #455). Só as etapas de MOTOR
        (``scope == 'engine'``) aceitam o prefixo ``<conta>,<modelo>`` — a conta tem que EXISTIR e
        ser capaz de motor (``enabled_engine``; cobre tanto a assinatura/API que bypassa o ccr
        quanto o override de rota do ccr, ex.: ``openrouter,qwen``). Devolve a mensagem de erro
        (p/ 400) ou None se tudo ok. Determinístico (determinismo-primeiro): sem LLM."""
        engine_keys = {s.key for s in STAGES if s.scope == _ENG}
        engine_ids = {a.id for a in self._accounts.values() if a.enabled_engine}
        for key, raw in updates.items():
            if key not in engine_keys:
                continue  # etapas de gateway seguem livres (modelo puro do ccr)
            value = raw.strip()
            if "," not in value:
                continue  # sem prefixo = modelo de gateway puro → permitido
            prefix, _, model = value.partition(",")
            prefix = prefix.strip()
            if prefix not in engine_ids:
                return (
                    f"modelo '{value}': a conta '{prefix}' não existe ou não é conta de motor — "
                    "escolha uma conta válida ou um modelo sem prefixo (gateway)"
                )
            if not model.strip():
                exemplo = f"{prefix}," if prefix else "max,"
                return f"modelo '{value}': informe o modelo depois da vírgula, ex.: {exemplo}sonnet"
            # footgun da assinatura: conta Anthropic (OAuth/API) só serve modelos Claude. Um
            # `max,qwen/...` passa na validação da conta mas o endpoint devolve `unrecognized_model`
            # e o run morre obscuro ("Content block is not a text block"). Barra aqui.
            account = self._accounts[prefix]
            bare_model = model.strip()
            anthropic = (ProviderKind.ANTHROPIC_SUBSCRIPTION, ProviderKind.ANTHROPIC_API)
            # aceita o id cheio (claude-*) E os aliases que o CLI resolve (opus/sonnet/haiku)
            claude_like = ("claude", "opus", "sonnet", "haiku")
            if account.kind in anthropic and not bare_model.lower().startswith(claude_like):
                return (
                    f"modelo '{value}': a conta '{prefix}' é Anthropic (assinatura/API) e só serve "
                    f"modelos Claude — use um id/alias Claude "
                    f"(ex.: {prefix},claude-opus-4-8 ou {prefix},sonnet), não '{bare_model}'"
                )
        return None

    def snapshot(self) -> list[dict[str, object]]:
        """Estado atual por etapa (p/ a UI): override salvo + modelo efetivo + se é live.

        Etapas de MOTOR (``scope == 'engine'``) ganham ``engine_accounts`` (dropdown de conta) e
        ``routing`` (p/ onde o valor atual roteia) — assim o operador VÊ o destino e não configura
        errado em silêncio. Etapas de gateway mantêm a forma atual (compat)."""
        engine_accounts = self._engine_accounts()
        out: list[dict[str, object]] = []
        for s in STAGES:
            override = self._values.get(s.key, "")
            entry: dict[str, object] = {
                "key": s.key,
                "label": s.label,
                "default": s.default,
                "value": override,
                "effective": override or s.default or "(default do motor)",
                "live": s.live,
                "scope": s.scope,
            }
            if s.scope == _ENG:
                entry["is_engine"] = True
                entry["engine_accounts"] = engine_accounts
                entry["routing"] = self._routing_label(override or s.default)
            out.append(entry)
        return out

    def _apply_routing(self) -> None:
        self._gateway.set_routing(
            build_routing(
                cheap=self._values.get("CHEAP_MODEL", ""),
                judge=self._values.get("JUDGE_MODEL", ""),
                frontier=self._values.get("FRONTIER_MODEL", ""),
            )
        )

    async def set_models(self, updates: dict[str, str]) -> list[dict[str, object]]:
        """Persiste as trocas (app_config) e aplica ao vivo. Chaves desconhecidas são ignoradas;
        valor vazio volta a etapa ao default. Devolve o snapshot atualizado."""
        clean = {k: v.strip() for k, v in updates.items() if k in _KEYS}
        if not clean:
            return self.snapshot()
        self._values.update(clean)
        await self._store.set_app_config(dict(clean), self._now())

        # gateway (cheap/judge/frontier) — rebuilda a cadeia de roteamento
        if clean.keys() & {"CHEAP_MODEL", "JUDGE_MODEL", "FRONTIER_MODEL"}:
            self._apply_routing()
        # motores (lidos por run)
        if "REFINE_MODEL" in clean and (eng := self._engines.get("refine")) is not None:
            eng.set_model(clean["REFINE_MODEL"])
        if "ROBOTO_ENGINE_MODEL" in clean and (eng := self._engines.get("impl")) is not None:
            eng.set_model(clean["ROBOTO_ENGINE_MODEL"])
        # lidos do env por chamada (STRONG) / no boot (ENGINE, JEV) — mantém o env coerente
        for env_key in ("ROBOTO_ENGINE_MODEL", "ROBOTO_STRONG_MODEL", "JEV_MODEL"):
            if env_key in clean:
                os.environ[env_key] = clean[env_key]
        return self.snapshot()
