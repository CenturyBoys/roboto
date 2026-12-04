"""Adapter do Codex CLI (OpenAI) — motor de coding alternativo (D22, Fatia 4 / trilha O).

Backeado pelo binário `codex exec --json` (one-shot, full-auto): é o primitivo certo para o nosso
uso de IMPLEMENTAÇÃO autônoma (sem aprovação por ação — o impl roda full-auto, igual ao Claude Code
em bypassPermissions). O stream JSONL do `exec` é mapeado para `EngineEvent`. Resume por thread id
(`codex exec resume <id>`), que o CLI persiste em `$CODEX_HOME`.

ATENÇÃO (como em `claude_code.py`): o schema do `exec --json` é NÃO-VERSIONADO/instável (ver
`engines/capabilities.py:CODEX_CAPS`). Por isso o parser (`parse_codex_line`) é TOLERANTE e best-
effort — valide contra a versão instalada do `codex` no PoC. A assinatura ChatGPT entra via login
único (`codex login`, device-code) persistido em `$CODEX_HOME/auth.json`; a conta `openai_api` usa
`OPENAI_API_KEY`. O host injeta isso por env (`_auth_env`), sem mutar o processo pai.

Não é exercitado de ponta a ponta no CI (precisa do binário + login); o parser e a montagem de
comando/env são puros e testados.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

from roboto.engines.port import EngineEvent, EngineEventKind, RunSpec
from roboto.llm.providers import ProviderAccount, ProviderKind
from roboto.orchestrator.model import Engine, Error
from roboto.result import Ok, Result


@dataclass(frozen=True)
class CodexParsed:
    """Resultado de interpretar UMA linha JSONL do `codex exec --json`."""

    session_id: str = ""  # thread/session id capturado (vazio = a linha não trouxe)
    event: EngineEvent | None = None  # evento a emitir (None = linha só de controle)


def _first_str(obj: dict[str, object], *keys: str) -> str:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def parse_codex_line(obj: dict[str, object]) -> CodexParsed:
    """Mapeia uma linha do stream do Codex para (session_id?, EngineEvent?). TOLERANTE: tipos
    desconhecidos viram CodexParsed vazio (ignorados). Pura e testável — o coração do adapter."""
    etype = _first_str(obj, "type", "msg_type")
    # id da thread/sessão — chega cedo (thread.started) e também em outros eventos
    sid = _first_str(obj, "thread_id", "session_id")
    if not sid:
        thread = obj.get("thread")
        if isinstance(thread, dict):
            sid = _first_str(thread, "id", "thread_id")

    # erro terminal
    if etype == "error" or "error" in etype:
        msg = _first_str(obj, "message", "error") or "codex: erro"
        return CodexParsed(sid, EngineEvent(EngineEventKind.FAILED, text=msg))

    # fim de turno/execução — carrega usage
    if etype in ("turn.completed", "turn.failed", "thread.completed"):
        usage = obj.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        tin = int(usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0)
        tout = int(usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0)
        if etype == "turn.failed":
            return CodexParsed(sid, EngineEvent(EngineEventKind.FAILED, text="codex: turno falhou"))
        return CodexParsed(
            sid, EngineEvent(EngineEventKind.FINISHED, tokens_in=tin, tokens_out=tout)
        )

    # item (mensagem do agente / comando / patch). O envelope pode ser item.* com `item` aninhado,
    # ou o próprio objeto já ser o item (schema varia por versão).
    item = obj.get("item")
    item = item if isinstance(item, dict) else obj
    itype = _first_str(item, "type", "item_type")
    if itype in ("agent_message", "assistant_message", "message"):
        text = _first_str(item, "text", "content", "message")
        if text:
            return CodexParsed(sid, EngineEvent(EngineEventKind.MESSAGE, text=text))
    _tool_types = (
        "command_execution", "command", "tool_call", "function_call", "file_change", "patch"
    )
    if itype in _tool_types:
        tool = _first_str(item, "command", "name", "tool", "path") or itype
        return CodexParsed(sid, EngineEvent(EngineEventKind.TOOL_CALL, tool=tool))

    return CodexParsed(sid)  # linha de controle (thread.started, turn.started, reasoning…) → só sid


# env var que carrega a API key do provider custom, por tipo de conta (convenção do provedor).
_ENV_KEY_FOR: dict[ProviderKind, str] = {
    ProviderKind.OPENROUTER: "OPENROUTER_API_KEY",
    ProviderKind.OPENAI_API: "OPENAI_API_KEY",
}


def resolve_codex_provider(
    accounts: dict[str, ProviderAccount], account_id: str
) -> tuple[list[str], dict[str, str]]:
    """A partir da conta referida, devolve (flags `-c` do codex, env). Pura/testável.

    - **OpenRouter / OpenAI (API key):** configura um `model_provider` CUSTOM apontando pro base_url
      da conta (wire_api "chat"). É isto que deixa o Codex rodar o MESMO LLM da OpenRouter que o
      gateway já usa — trocar o engine (Claude Code ↔ Codex) mantém o modelo.
    - **Assinatura ChatGPT:** usa o login do `$CODEX_HOME` (`codex login`); só neutraliza a API key
      herdada p/ não cair no modo api-key (que cobraria à parte em vez da assinatura).
    - Conta ausente/sem credencial → sem mudança (herda o ambiente)."""
    account = accounts.get(account_id)
    if account is None:
        return [], {}
    if account.blocked or not account.use_engine:
        # operador bloqueou a conta ou desligou o papel motor → herda o ambiente (sem provider
        # custom), igual a conta ausente. Enforcement duro do toggle (trilha O).
        return [], {}
    if account.kind is ProviderKind.OPENAI_SUBSCRIPTION:
        return [], {"OPENAI_API_KEY": ""}
    if account.kind in _ENV_KEY_FOR and account.api_key:
        env_key = _ENV_KEY_FOR[account.kind]
        pid = account.id  # o id da conta é o id do provider no codex
        base = account.effective_base_url()
        args = [
            "-c", f"model_provider={pid}",
            "-c", f'model_providers.{pid}.name="{pid}"',
            "-c", f'model_providers.{pid}.base_url="{base}"',
            "-c", f'model_providers.{pid}.env_key="{env_key}"',
            "-c", f'model_providers.{pid}.wire_api="chat"',
        ]
        return args, {env_key: account.api_key}
    return [], {}


def build_codex_argv(
    *,
    model: str,
    workdir: str,
    provider_args: list[str] | None = None,
    json_mode: bool = True,
    resume_session_id: str = "",
) -> list[str]:
    """Monta o argv do `codex exec` (full-auto p/ impl autônomo). Pura/testável.
    O prompt vai por STDIN (evita limite de tamanho/escape de arg)."""
    argv = ["codex", "exec"]
    if resume_session_id:
        argv += ["resume", resume_session_id]
    if json_mode:
        argv.append("--json")
    argv += ["--cd", workdir, "--full-auto"]
    argv += provider_args or []  # model_provider custom (OpenRouter/OpenAI) — mantém o LLM atual
    if model:
        argv += ["-m", model]
    argv.append("-")  # lê o prompt do STDIN
    return argv


class CodexEngine:
    def __init__(
        self,
        *,
        model: str = "",
        accounts: dict[str, ProviderAccount] | None = None,
    ) -> None:
        self._model = model
        self._accounts = accounts or {}
        self._spec: RunSpec | None = None
        self._session_id = ""
        self._interrupt = asyncio.Event()
        self._proc: asyncio.subprocess.Process | None = None

    def set_model(self, model: str) -> None:
        """Hot-reload do modelo (switcher ao vivo) — vale do próximo run."""
        self._model = model

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
        self._accounts = dict(accounts)

    @property
    def engine(self) -> Engine:
        return Engine.CODEX

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def interrupt_requested(self) -> bool:
        return self._interrupt.is_set()

    async def start(self, spec: RunSpec) -> Result[str, Error]:
        self._spec = spec
        self._session_id = spec.resume_session_id or ""
        return Ok(self._session_id)  # id real chega no stream (thread.started)

    def _resolve(self) -> tuple[str, list[str], dict[str, str]]:
        """Modelo efetivo ("conta,modelo" → pelado) + flags de provider + env. O prefixo da conta
        seleciona o provider (OpenRouter/OpenAI/assinatura)."""
        ref = (self._spec.model if self._spec else "") or self._model
        if "," in ref:
            account_id, _, model = ref.partition(",")
            args, env = resolve_codex_provider(self._accounts, account_id.strip())
            return model.strip(), args, env
        return ref.strip(), [], {}

    async def events(self) -> AsyncIterator[EngineEvent]:
        if self._spec is None:
            return
        self._interrupt.clear()
        import os

        model, provider_args, auth = self._resolve()
        argv = build_codex_argv(
            model=model, workdir=self._spec.workdir,
            provider_args=provider_args, resume_session_id=self._session_id,
        )
        env = {**os.environ, **auth}
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        self._proc = proc
        if proc.stdin is not None:
            proc.stdin.write(self._spec.prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()

        finished = False
        assert proc.stdout is not None
        async for raw in proc.stdout:
            if self._interrupt.is_set():
                proc.terminate()
                yield EngineEvent(EngineEventKind.FAILED, text="interrompido pelo humano")
                return
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue  # schema instável: ignora linha não-JSON (ruído/log)
            if not isinstance(obj, dict):
                continue
            parsed = parse_codex_line(obj)
            if parsed.session_id:
                self._session_id = parsed.session_id
            if parsed.event is not None:
                if parsed.event.kind is EngineEventKind.FINISHED:
                    finished = True
                yield parsed.event

        await proc.wait()
        # o processo terminou sem um turn.completed explícito → deriva do returncode.
        if not finished:
            if proc.returncode == 0:
                yield EngineEvent(EngineEventKind.FINISHED)
            else:
                err = b""
                if proc.stderr is not None:
                    err = await proc.stderr.read()
                detail = err.decode(errors="replace").strip() or f"codex saiu com {proc.returncode}"
                yield EngineEvent(EngineEventKind.FAILED, text=detail)

    async def respond(self, answer: str) -> Result[None, Error]:
        # retomada = novo start(resume_session_id) com a resposta no prompt (igual Claude Code).
        return Ok(None)

    async def interrupt(self) -> Result[None, Error]:
        self._interrupt.set()
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
        return Ok(None)
