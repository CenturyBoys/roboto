"""CodexEngine — partes puras (parser JSONL, argv, provider) + identidade. Sem o binário codex."""

from __future__ import annotations

from roboto.engines.codex import (
    CodexEngine,
    build_codex_argv,
    parse_codex_line,
    resolve_codex_provider,
)
from roboto.engines.port import EngineEventKind, RunSpec
from roboto.llm.providers import (
    ProviderAccount,
    ProviderKind,
    default_openrouter_account,
    merge_accounts,
)
from roboto.orchestrator.model import Engine
from roboto.result import Ok


def test_identidade_e_engine() -> None:
    assert CodexEngine().engine is Engine.CODEX


async def test_start_guarda_resume_id() -> None:
    eng = CodexEngine()
    started = await eng.start(
        RunSpec(tenant="t", repo="o/r", workdir="/work", prompt="x", resume_session_id="thr-1")
    )
    assert isinstance(started, Ok)
    assert started.value == "thr-1" and eng.session_id == "thr-1"


# --- parser do stream JSONL (tolerante) ---


def test_parse_thread_started_so_captura_sid() -> None:
    p = parse_codex_line({"type": "thread.started", "thread_id": "thr-9"})
    assert p.session_id == "thr-9" and p.event is None


def test_parse_agent_message_vira_message() -> None:
    item = {"type": "agent_message", "text": "oi"}
    p = parse_codex_line({"type": "item.completed", "item": item})
    assert p.event is not None
    assert p.event.kind is EngineEventKind.MESSAGE and p.event.text == "oi"


def test_parse_command_vira_tool_call() -> None:
    p = parse_codex_line(
        {"type": "item.started", "item": {"type": "command_execution", "command": "pytest -q"}}
    )
    assert p.event is not None
    assert p.event.kind is EngineEventKind.TOOL_CALL and p.event.tool == "pytest -q"


def test_parse_turn_completed_finished_com_usage() -> None:
    usage = {"input_tokens": 10, "output_tokens": 5}
    p = parse_codex_line({"type": "turn.completed", "usage": usage})
    assert p.event is not None
    assert p.event.kind is EngineEventKind.FINISHED
    assert p.event.tokens_in == 10 and p.event.tokens_out == 5


def test_parse_error_vira_failed() -> None:
    p = parse_codex_line({"type": "error", "message": "boom"})
    assert p.event is not None
    assert p.event.kind is EngineEventKind.FAILED and p.event.text == "boom"


def test_parse_desconhecido_e_ignorado() -> None:
    assert parse_codex_line({"type": "reasoning", "delta": "..."}).event is None


# --- argv + provider (OpenRouter mantém o LLM atual ao trocar de engine) ---


def test_argv_full_auto_stdin() -> None:
    argv = build_codex_argv(model="gpt-5-codex", workdir="/work/o/r")
    assert argv[:2] == ["codex", "exec"]
    assert "--full-auto" in argv and "--json" in argv
    assert argv[-1] == "-"  # prompt via stdin
    assert "--cd" in argv and "/work/o/r" in argv
    assert argv[argv.index("-m") + 1] == "gpt-5-codex"


def test_argv_resume_prepende_subcomando() -> None:
    argv = build_codex_argv(model="", workdir="/w", resume_session_id="thr-2")
    assert argv[:4] == ["codex", "exec", "resume", "thr-2"]


def test_provider_openrouter_configura_model_provider_custom() -> None:
    accounts = merge_accounts(default_openrouter_account("sk-or-xyz"), [])
    args, env = resolve_codex_provider(accounts, "openrouter")
    joined = " ".join(args)
    assert "model_provider=openrouter" in joined
    assert "base_url=\"https://openrouter.ai/api/v1\"" in joined
    assert "env_key=\"OPENROUTER_API_KEY\"" in joined
    assert 'wire_api="chat"' in joined
    assert env == {"OPENROUTER_API_KEY": "sk-or-xyz"}  # mesmo LLM da OpenRouter, agora no Codex


def test_provider_assinatura_usa_login_do_codex_home() -> None:
    accounts = merge_accounts(
        default_openrouter_account("k"),
        [ProviderAccount(id="chatgpt", kind=ProviderKind.OPENAI_SUBSCRIPTION, oauth_token="t")],
    )
    args, env = resolve_codex_provider(accounts, "chatgpt")
    assert args == []  # usa o auth.json do $CODEX_HOME
    assert env == {"OPENAI_API_KEY": ""}  # neutraliza a key herdada (senão cobraria à parte)


def test_provider_conta_inexistente_nao_mexe() -> None:
    assert resolve_codex_provider({}, "fantasma") == ([], {})
