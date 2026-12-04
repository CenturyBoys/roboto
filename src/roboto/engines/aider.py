"""Adapter do Aider — motor de coding OPEN-SOURCE (D22, trilha O).

Aider (Apache-2.0) fala com qualquer LLM via litellm: OpenRouter, Anthropic/OpenAI diretos e Ollama
local. Roda não-interativo (`aider --message … --yes-always`), edita o repo e **auto-commita** no
branch — o que o ciclo de PR consome. Sem JSON de eventos (diferente do Codex): o stdout é texto,
mapeado como MESSAGE; a conclusão vem pelo returncode. Trocar de engine mantendo o LLM: aponte o
modelo para a conta OpenRouter (ex.: `openrouter,qwen/qwen3-coder`) — vira `openrouter/qwen/...`
no litellm, mesmo modelo que o gateway usa, sem assinatura nenhuma.

Precisa do binário `aider` na imagem (via pipx, isolado). Não roda no CI; o mapeamento de modelo/env
e a montagem do argv são puros e testados.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass

from roboto.engines.port import EngineEvent, EngineEventKind, RunSpec
from roboto.llm.providers import ProviderAccount, ProviderKind
from roboto.orchestrator.model import Engine, Error
from roboto.result import Ok, Result

# prefixo litellm + env da API key por tipo de conta (só API key — Aider não usa assinatura)
_LITELLM: dict[ProviderKind, tuple[str, str]] = {
    ProviderKind.OPENROUTER: ("openrouter", "OPENROUTER_API_KEY"),
    ProviderKind.OPENAI_API: ("openai", "OPENAI_API_KEY"),
    ProviderKind.ANTHROPIC_API: ("anthropic", "ANTHROPIC_API_KEY"),
}


@dataclass(frozen=True)
class AiderTarget:
    model: str  # id no formato litellm "<provider>/<modelo>" (vazio = default do aider)
    env: dict[str, str]


def resolve_aider_target(
    model_ref: str, accounts: dict[str, ProviderAccount], default_account: str = "openrouter"
) -> AiderTarget:
    """Resolve "conta,modelo" (ou "modelo" cru → conta default) para (model litellm, env). Puro.

    Conta de API key → prefixa com o provider do litellm e seta a env key. Conta de assinatura
    (não serve o Aider, que é API-based) ou inexistente → devolve o modelo como veio, sem env."""
    if "," in model_ref:
        account_id, _, model = model_ref.partition(",")
        account_id, model = account_id.strip(), model.strip()
    else:
        account_id, model = default_account, model_ref.strip()
    account = accounts.get(account_id)
    # bloqueada / papel motor desligado pelo operador → modelo cru, sem env (enforcement, trilha O)
    if account is None or account.blocked or not account.use_engine:
        return AiderTarget(model=model_ref.strip(), env={})
    if account.kind not in _LITELLM or not account.api_key:
        return AiderTarget(model=model_ref.strip(), env={})
    prefix, env_key = _LITELLM[account.kind]
    litellm_model = f"{prefix}/{model}" if model else ""
    return AiderTarget(model=litellm_model, env={env_key: account.api_key})


def build_aider_argv(*, model: str, workdir: str) -> list[str]:
    """argv do Aider não-interativo (full-auto). O prompt vai por `--message` (posto em events).
    Pura/testável. `--yes-always` responde os prompts; `--no-stream` facilita o parse por linha."""
    argv = ["aider", "--yes-always", "--no-stream", "--no-check-update"]
    if model:
        argv += ["--model", model]
    return argv


class AiderEngine:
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
        self._model = model

    def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
        self._accounts = dict(accounts)

    @property
    def engine(self) -> Engine:
        return Engine.AIDER

    @property
    def session_id(self) -> str:
        return self._session_id

    async def start(self, spec: RunSpec) -> Result[str, Error]:
        self._spec = spec
        self._session_id = ""  # Aider opera sobre o git do repo; não há sessão nativa retomável
        return Ok("")

    async def events(self) -> AsyncIterator[EngineEvent]:
        if self._spec is None:
            return
        self._interrupt.clear()
        ref = (self._spec.model or self._model) or ""
        target = resolve_aider_target(ref, self._accounts)
        argv = build_aider_argv(model=target.model, workdir=self._spec.workdir)
        argv += ["--message", self._spec.prompt]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self._spec.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **target.env},
        )
        self._proc = proc
        assert proc.stdout is not None
        async for raw in proc.stdout:
            if self._interrupt.is_set():
                proc.terminate()
                yield EngineEvent(EngineEventKind.FAILED, text="interrompido pelo humano")
                return
            line = raw.decode(errors="replace").rstrip()
            if line:
                yield EngineEvent(EngineEventKind.MESSAGE, text=line)
        await proc.wait()
        if proc.returncode == 0:
            yield EngineEvent(EngineEventKind.FINISHED)
        else:
            err = b""
            if proc.stderr is not None:
                err = await proc.stderr.read()
            detail = err.decode(errors="replace").strip() or f"aider saiu com {proc.returncode}"
            yield EngineEvent(EngineEventKind.FAILED, text=detail)

    async def respond(self, answer: str) -> Result[None, Error]:
        return Ok(None)

    async def interrupt(self) -> Result[None, Error]:
        self._interrupt.set()
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
        return Ok(None)
