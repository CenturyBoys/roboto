"""Adapter do Claude Code (Agent SDK) — motor de coding real (D22).

Backeado por **Qwen via claude-code-router** (`ANTHROPIC_BASE_URL`). Mapeia o stream do SDK para
`EngineEvent`; start/resume por `session_id`. A **aprovação por ação** (#265) liga o callback
`can_use_tool` ao gate humano (`app.approval_gate` → `SessionHub`/`interaction`): em
`permission_mode="default"`, cada ação que pede permissão espera o OK humano antes de executar. A
**interrupção** é cooperativa (corta entre mensagens); o abortar HARD de uma ação em curso é o
caminho `ClaudeSDKClient.interrupt` do co-piloto. O binding com o SDK vivo valida no PoC (N2/N3).
Import do SDK é **lazy** (não quebra o tier-1 quando o SDK não está instalado); dispatch por nome de
tipo evita acoplar à forma exata das classes do SDK.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from roboto.engines.auth import resolve_engine_auth
from roboto.engines.port import EngineEvent, EngineEventKind, RunSpec
from roboto.llm.providers import ProviderAccount
from roboto.orchestrator.model import Engine, Error
from roboto.result import Err, Ok, Result

if TYPE_CHECKING:  # só p/ anotação: evita a inversão de camada (app→engines) em runtime
    from roboto.app.approval_gate import ApprovalCallback


def _is_max_turns(subtype: str, result: str) -> bool:
    """O ResultMessage de erro é 'bateu o max_turns'? (p/ decidir resume vs FAILED, #232). Pura."""
    s = (subtype or "").lower()
    r = (result or "").lower()
    return "max_turn" in s or "maximum number of turns" in r or "maximum turns" in r


def _over_token_budget(tokens_in: int, tokens_out: int, budget: int) -> bool:
    """Estourou o budget de tokens do run? (#242 Fatia 2) — budget<=0 desliga. Pura/testável."""
    return budget > 0 and (tokens_in + tokens_out) > budget


def _bash_timeout_env() -> dict[str, str]:
    """Env que CAPA o tempo de cada Bash tool-call do CLI (anti-stall, determinístico).

    O Claude Code respeita BASH_DEFAULT_TIMEOUT_MS (teto padrão por comando) e BASH_MAX_TIMEOUT_MS
    (teto máximo que o modelo pode pedir). Mantemos os dois ABAIXO do watchdog de inatividade
    (ROBOTO_ENGINE_IDLE_TIMEOUT, default 300s): assim o CLI mata um comando pendurado e devolve o
    erro ao modelo (que se adapta) ANTES do idle-timeout abortar o turno e deixar um subprocesso
    órfão. Configurável; lido em call-time (vale a troca ao vivo)."""
    default_ms = os.environ.get("ROBOTO_BASH_DEFAULT_TIMEOUT_MS", "120000") or "120000"
    max_ms = os.environ.get("ROBOTO_BASH_MAX_TIMEOUT_MS", "240000") or "240000"
    return {"BASH_DEFAULT_TIMEOUT_MS": default_ms, "BASH_MAX_TIMEOUT_MS": max_ms}


class ClaudeCodeEngine:
    def __init__(
        self,
        *,
        model: str = "",
        # acceptEdits: libera edição de arquivo sem a flag bloqueada como root (PoC validou).
        # Autonomia total (git/pnpm/PR) exige bypassPermissions -> rodar o container NÃO-root.
        permission_mode: str = "acceptEdits",
        allowed_tools: list[str] | None = None,
        # least privilege por task (H): ferramentas NEGADAS (ex.: mutação p/ agente read-only).
        disallowed_tools: list[str] | None = None,
        mcp_servers: dict[str, object] | None = None,  # ex.: code-intel (ide_cc) — F, menos token
        max_turns: int = 0,  # teto de turnos (0 = sem teto); backstop contra sprawl/runaway (token)
        # resume-on-max_turns (#232): ao bater o max_turns, RESUME a sessão (continua de onde parou,
        # WIP salvo no /work) em vez de FAILED. 0 = sem resume (comportamento antigo).
        max_resumes: int = 0,
        # thinking budget: liga o reasoning (ccr mapeia thinking→reasoning). NECESSÁRIO p/ modelos
        # reasoning-mandatory via OpenRouter (ex.: gpt-oss — senão 400 "cannot be disabled").
        max_thinking_tokens: int = 0,
        # budget de tokens por run (#242 Fatia 2): estourou → NÃO resume e termina (provável
        # flailing). Corta a multiplicação do burn (exec #80: 194k). 0 = sem budget.
        token_budget: int = 0,
        # buffer do stdout do SDK (default 1MB mata run verboso, #70/#83). 0 = default do SDK.
        max_buffer_size: int = 0,
        # cap de tool-calls por run (#242): modelo fraco flaila (exec #96: 172 tools, 3.4M tokens).
        # O budget de token só checa no fim do segmento — o cap de tools corta MID-STREAM. 0 = sem.
        max_tools: int = 0,
        # aprovação por ação (#265, D24/H): quando setado, o motor roda em permission_mode="default"
        # e cada ação que pede permissão passa por este callback (gate humano via SessionHub) ANTES
        # de executar. None = sem gate por ação (comportamento antigo: acceptEdits/bypass).
        approval: ApprovalCallback | None = None,
        # contas de provedor de MOTOR (trilha O): um id de modelo "conta,modelo" cujo prefixo bate
        # com uma conta Anthropic (assinatura/API direta) faz o run sair do ccr e autenticar com a
        # credencial da conta (env por-chamada). Vazio = comportamento legado (ccr/env herdado).
        accounts: dict[str, ProviderAccount] | None = None,
    ) -> None:
        self._model = model
        self._accounts: dict[str, ProviderAccount] = accounts or {}
        self._permission_mode = permission_mode
        self._allowed_tools = allowed_tools or []
        self._disallowed_tools = disallowed_tools or []
        self._mcp_servers = mcp_servers
        self._max_turns = max_turns
        self._max_resumes = max_resumes
        self._max_thinking_tokens = max_thinking_tokens
        self._token_budget = token_budget
        self._max_buffer_size = max_buffer_size
        self._max_tools = max_tools
        self._approval = approval
        self._interrupt = asyncio.Event()
        self._spec: RunSpec | None = None
        self._session_id = ""
        # endpoint do ccr em var PRÓPRIA (ROBOTO_CCR_*, setada pelo entrypoint) — o env herdado fica
        # LIMPO de ANTHROPIC_BASE_URL (senão TODO run ia pro ccr, inclusive assinatura). Injetamos o
        # ccr POR-RUN só no caminho legado/OpenRouter; a assinatura usa OAuth sem base_url.
        self._ccr_base_url = os.environ.get("ROBOTO_CCR_BASE_URL", "")
        self._ccr_auth_token = os.environ.get("ROBOTO_CCR_AUTH_TOKEN", "")
        # tokens acumulados do run atual, EXPOSTOS p/ o ciclo ler mesmo quando o events() estoura
        # por stall (sem FINISHED) — senão o custo da falha some do llm_call (anti-burn, custo).
        self._tokens_in = 0
        self._tokens_out = 0

    def set_approval(self, approval: ApprovalCallback | None) -> None:
        """Liga/desliga o gate por ação neste motor (#271). Com ele, `events()` roda em
        `permission_mode="default"` e cada ação passa pelo callback (policy → auto/ask/off)."""
        self._approval = approval

    def set_model(self, model: str) -> None:
        """Troca o modelo do motor EM MEMÓRIA (hot-reload do switcher). Vale do próximo run em
        diante (o modelo por-run do spec ainda tem precedência). Vazio = default do ccr."""
        self._model = model

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
        """Troca o registro de contas de motor EM MEMÓRIA (ao salvar/logar conta pela UI)."""
        self._accounts = dict(accounts)

    def _resolve_auth(self, model_ref: str) -> tuple[str | None, dict[str, str]]:
        """Modelo efetivo + env por-chamada para autenticar o run (puro, testável sem SDK).

        O ambiente herdado é LIMPO (o entrypoint não exporta mais ANTHROPIC_BASE_URL global — isso
        sequestrava TODO run pro ccr). Então setamos o endpoint POR-RUN:
        - caminho legado/OpenRouter (sem conta de motor) → aponta p/ o ccr (ANTHROPIC_BASE_URL +
          ANTHROPIC_AUTH_TOKEN das vars ROBOTO_CCR_*);
        - conta Anthropic (assinatura/API direta) → OAuth/API key, SEM base_url (vai p/ anthropic).

        Devolve SEMPRE um dict (nunca None): o claude-agent-sdk ≥0.2.189 faz `{**options.env}` ao
        montar o subprocesso — `env=None` estoura `'NoneType' object is not a mapping`."""
        auth = resolve_engine_auth(model_ref, self._accounts)
        if not auth.env_set and not auth.env_unset:
            # legado/OpenRouter: aponta explicitamente pro ccr (env herdado não tem mais o base_url)
            ccr: dict[str, str] = {}
            if self._ccr_base_url:
                ccr["ANTHROPIC_BASE_URL"] = self._ccr_base_url
                ccr["ANTHROPIC_AUTH_TOKEN"] = self._ccr_auth_token
            return (auth.model or None), ccr
        # conta de motor: só a credencial da conta. NÃO emite ANTHROPIC_BASE_URL (herdado já limpo)
        # — nada de string vazia que o CLI não trata como ausente. Unsets só p/ chaves tóxicas.
        env: dict[str, str] = dict(auth.env_set)
        for key in auth.env_unset:
            if key != "ANTHROPIC_BASE_URL":  # base_url não está no env limpo; "" confundiria o CLI
                env[key] = ""
        return (auth.model or None), env

    @property
    def engine(self) -> Engine:
        return Engine.CLAUDE_CODE

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def tokens_in(self) -> int:
        return self._tokens_in

    @property
    def tokens_out(self) -> int:
        return self._tokens_out

    @property
    def interrupt_requested(self) -> bool:
        return self._interrupt.is_set()

    async def start(self, spec: RunSpec) -> Result[str, Error]:
        # FAIL-FAST: o motor depende do CLI `claude` (o claude_agent_sdk o spawna). Binário ausente
        # no PATH (ex.: imagem sem WITH_ENGINE=1) → falha AQUI com motivo claro, em vez de retornar
        # Ok e estourar ImportError mudo lá no events() deixando o run preso em RUNNING.
        import shutil

        if shutil.which("claude") is None:
            return Err(Error(
                "engine",
                "motor claude_code indisponível: CLI `claude` ausente no PATH "
                "(imagem buildada sem WITH_ENGINE=1?)",
            ))
        self._spec = spec
        self._session_id = spec.resume_session_id or ""
        return Ok(self._session_id)  # id real chega no ResultMessage durante events()

    async def events(self) -> AsyncIterator[EngineEvent]:
        if self._spec is None:
            return
        self._interrupt.clear()  # começo de run: limpa um pedido de interrupção de um run anterior
        from claude_agent_sdk import ClaudeAgentOptions, query  # lazy; validar versão no PoC

        # gate por ação (#265): em permission_mode="default", o SDK chama `can_use_tool` ANTES de
        # cada ação que pede permissão; o callback aguarda o humano e devolve allow/deny (seam fino:
        # a decisão pura vive em app.approval_gate, testável sem o SDK).
        can_use_tool = self._build_can_use_tool()
        permission_mode = "default" if self._approval is not None else self._permission_mode

        # auth por-run (trilha O): o modelo por-run do spec tem precedência sobre o fixo; o prefixo
        # pode apontar p/ uma conta Anthropic (assinatura/API direta) → bypass do ccr via env.
        engine_model, engine_env = self._resolve_auth((self._spec.model or self._model) or "")
        # guard-rail determinístico de STALL: o CLI respeita BASH_*_TIMEOUT_MS; com o teto ABAIXO do
        # watchdog de inatividade, um Bash que pendura (dev server / `watch` / espera stdin) é morto
        # pelo próprio CLI e o controle volta ao modelo — ANTES do idle-timeout matar o turno e
        # vazar o subprocesso. Prevenir > remediar (não gastar o gerente num processo travado à toa)
        engine_env = {**_bash_timeout_env(), **engine_env}  # auth vence em conflito (não há)

        resume_id = self._spec.resume_session_id or None
        prompt = self._spec.prompt
        resumes_left = self._max_resumes
        tin_acc = tout_acc = 0  # tokens acumulam entre os segmentos (resume)
        self._tokens_in = self._tokens_out = 0  # espelho exposto (lido pelo ciclo mesmo em stall)
        tool_count = 0  # cap de flailing (#242/#96): total de tool-calls do run; corta MID-STREAM
        while True:
            options = ClaudeAgentOptions(
                cwd=self._spec.workdir,
                permission_mode=permission_mode,
                can_use_tool=can_use_tool,
                allowed_tools=self._allowed_tools,
                disallowed_tools=self._disallowed_tools,  # least privilege por task (H)
                resume=resume_id,
                # modelo por-run (spec.model) tem precedência sobre o fixo do construtor: deixa o
                # right-sizing escolher o tier por tarefa (ver app/tiering.py). engine_model já veio
                # "pelado" quando a conta faz bypass do ccr (ver _resolve_auth).
                model=engine_model,
                # env por-chamada (trilha O): auth de assinatura/API direta sem mutar o processo;
                # `{}` = ambiente herdado (ccr), caminho legado (nunca None — o SDK ≥0.2.189 faz
                # `{**env}` e estoura em None).
                env=engine_env,
                mcp_servers=self._mcp_servers,  # code-intel (navegação semântica, F)
                max_turns=self._max_turns or None,
                max_thinking_tokens=self._max_thinking_tokens or None,  # liga reasoning (gpt-oss)
                # buffer do stdout NDJSON do SDK (default 1MB). Modelo verboso (qwen-80b) emite uma
                # mensagem única >1MB → "JSON message exceeded buffer" MATAVA o run (#70/#83). Sobe.
                max_buffer_size=self._max_buffer_size or None,
            )
            hit_max = False
            async for message in query(prompt=prompt, options=options):
                if self._interrupt.is_set():  # cancelamento cooperativo (#265): corta entre msgs
                    yield EngineEvent(EngineEventKind.FAILED, text="interrompido pelo humano")
                    return
                name = type(message).__name__
                # captura o session_id nativo CEDO: o AssistantMessage já o carrega (chega durante o
                # trabalho) e o SystemMessage(init) traz no `data`. Antes só líamos no ResultMessage
                # (fim) — um stall precoce não deixava id p/ o humano retomar a sessão (#1042).
                sid = str(getattr(message, "session_id", "") or "")
                if not sid and name == "SystemMessage":
                    sid = str((getattr(message, "data", {}) or {}).get("session_id", "") or "")
                if sid:
                    self._session_id = sid
                if name == "AssistantMessage":
                    for block in getattr(message, "content", []) or []:
                        if hasattr(block, "text"):
                            yield EngineEvent(EngineEventKind.MESSAGE, text=str(block.text))
                        elif hasattr(block, "name"):  # tool_use
                            yield EngineEvent(EngineEventKind.TOOL_CALL, tool=str(block.name))
                            tool_count += 1
                            # cap de flailing (#96): modelo fraco loopa (172 tools, 3.4M tokens). O
                            # budget de token só vê no fim do segmento — o cap de tool corta AGORA.
                            if self._max_tools and tool_count > self._max_tools:
                                yield EngineEvent(
                                    EngineEventKind.FAILED,
                                    text=f"flailing: {tool_count} tool-calls (> {self._max_tools}) "
                                    "— abortado p/ não queimar token (provável loop)",
                                )
                                return
                elif name == "ResultMessage":
                    self._session_id = str(getattr(message, "session_id", "") or "")
                    usage = getattr(message, "usage", {}) or {}
                    tin_acc += int(usage.get("input_tokens", 0) or 0)
                    tout_acc += int(usage.get("output_tokens", 0) or 0)
                    self._tokens_in, self._tokens_out = tin_acc, tout_acc  # espelha p/ o ciclo
                    subtype = str(getattr(message, "subtype", "success"))
                    result_text = str(getattr(message, "result", "") or "")
                    over_budget = _over_token_budget(tin_acc, tout_acc, self._token_budget)
                    can_resume = (
                        resumes_left > 0
                        and bool(self._session_id)
                        and _is_max_turns(subtype, result_text)
                        and not over_budget  # #242: estourou o budget → NÃO resume (corta o burn)
                    )
                    if subtype == "success":
                        yield EngineEvent(
                            EngineEventKind.FINISHED, tokens_in=tin_acc, tokens_out=tout_acc
                        )
                    elif over_budget:
                        gasto = (tin_acc + tout_acc) // 1000
                        yield EngineEvent(
                            EngineEventKind.FAILED,
                            text=f"budget de tokens estourado ({gasto}k) — provável flailing",
                        )
                    elif can_resume:
                        hit_max = True  # RESUME (#232): não falha; WIP salvo no /work
                    else:
                        yield EngineEvent(EngineEventKind.FAILED, text=result_text or subtype)
            if hit_max:
                resumes_left -= 1
                resume_id = self._session_id
                prompt = (
                    "Você bateu o limite de turnos ANTES de concluir, mas seu trabalho JÁ ESTÁ "
                    "salvo no repo. CONTINUE de onde parou: NÃO recomece nem re-explore — finalize "
                    "só o que falta (ajuste final + self-check rápido do que mudou) e termine."
                )
                continue
            break
    def _build_can_use_tool(self) -> object | None:
        """Monta o callback do SDK que gateia cada ação (#265); `None` se não há gate configurado.

        Mapeia o `GateDecision` (puro, de `app.approval_gate`) pro `PermissionResult` do Agent SDK.
        O import do SDK é lazy (não quebra o tier-1); a decisão em si é testada sem o SDK vivo."""
        approval = self._approval
        if approval is None:
            return None
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny  # lazy

        async def can_use_tool(
            tool_name: str, tool_input: dict[str, object], _context: object
        ) -> object:
            decision = await approval(tool_name, dict(tool_input or {}))
            if decision.allow:
                return PermissionResultAllow()
            return PermissionResultDeny(message=decision.reason or "negado")

        return can_use_tool

    async def respond(self, answer: str) -> Result[None, Error]:
        # retomada = novo start(resume_session_id) com a resposta no prompt (N2)
        return Ok(None)

    async def interrupt(self) -> Result[None, Error]:
        # cancelamento COOPERATIVO: `events()` corta na próxima mensagem. (Interrupção HARD — a de
        # abortar uma ação em curso — é o caminho `ClaudeSDKClient.interrupt`, do co-piloto.)
        self._interrupt.set()
        return Ok(None)
