"""ClaudeCodeEngine — partes sem SDK (import lazy; events() precisa do SDK e não roda no CI)."""

from __future__ import annotations

import pytest

from roboto.engines.claude_code import ClaudeCodeEngine
from roboto.engines.port import RunSpec
from roboto.orchestrator.model import Engine
from roboto.result import Err, Ok


def _spec(resume: str | None = None) -> RunSpec:
    return RunSpec(
        tenant="acme", repo="acme/app", workdir="/work", prompt="faça X", resume_session_id=resume
    )


def _cli_presente(monkeypatch: pytest.MonkeyPatch) -> None:
    # finge que o CLI `claude` está no PATH (o CI não o instala) p/ testar a lógica de session
    monkeypatch.setattr("shutil.which", lambda _name: "/usr/local/bin/claude")


def test_engine_identity() -> None:
    assert ClaudeCodeEngine().engine is Engine.CLAUDE_CODE


async def test_start_returns_resume_id_without_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    _cli_presente(monkeypatch)
    engine = ClaudeCodeEngine()
    started = await engine.start(_spec(resume="sess-1"))
    assert isinstance(started, Ok)
    assert started.value == "sess-1"
    assert engine.session_id == "sess-1"


async def test_start_fresh_has_empty_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _cli_presente(monkeypatch)
    engine = ClaudeCodeEngine()
    started = await engine.start(_spec())
    assert isinstance(started, Ok)
    assert started.value == ""


async def test_start_fail_fast_sem_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    # camada 3 (gate #363): CLI ausente → Err com motivo claro, NÃO Ok cego que estoura mudo depois
    monkeypatch.setattr("shutil.which", lambda _name: None)
    started = await ClaudeCodeEngine().start(_spec())
    assert isinstance(started, Err)
    assert "indisponível" in started.error.message and "claude" in started.error.message


async def test_respond_and_interrupt_are_ok() -> None:
    engine = ClaudeCodeEngine()
    assert isinstance(await engine.respond("2"), Ok)
    assert isinstance(await engine.interrupt(), Ok)


def test_accepts_mcp_servers_for_code_intel() -> None:
    mcp = {"code-intel": {"command": "code-intel-mcp"}}
    engine = ClaudeCodeEngine(mcp_servers=mcp)  # type: ignore[arg-type]
    assert engine._mcp_servers == mcp


def test_accepts_disallowed_tools_for_least_privilege() -> None:
    engine = ClaudeCodeEngine(disallowed_tools=["Write", "Edit", "Bash"])
    assert engine._disallowed_tools == ["Write", "Edit", "Bash"]


def test_disallowed_tools_default_empty() -> None:
    assert ClaudeCodeEngine()._disallowed_tools == []


def test_accepts_max_buffer_size() -> None:
    # #70/#83: buffer do SDK (default 1MB) mata run verboso → configurável
    assert ClaudeCodeEngine(max_buffer_size=10_485_760)._max_buffer_size == 10_485_760
    assert ClaudeCodeEngine()._max_buffer_size == 0  # 0 = default do SDK


# --- resume-on-max_turns (#232) -----------------------------------------------------------------
import sys  # noqa: E402
import types  # noqa: E402

from roboto.engines.claude_code import (  # noqa: E402
    _bash_timeout_env,
    _is_max_turns,
    _over_token_budget,
)
from roboto.engines.port import EngineEventKind  # noqa: E402


def test_bash_timeout_env_default_abaixo_do_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    # anti-stall: o teto por-comando do Bash tem de ficar ABAIXO do watchdog de inatividade (300s)
    # p/ o CLI matar um comando pendurado ANTES do idle-timeout abortar o turno (e vazar o órfão).
    monkeypatch.delenv("ROBOTO_BASH_DEFAULT_TIMEOUT_MS", raising=False)
    monkeypatch.delenv("ROBOTO_BASH_MAX_TIMEOUT_MS", raising=False)
    env = _bash_timeout_env()
    assert env["BASH_DEFAULT_TIMEOUT_MS"] == "120000"
    assert env["BASH_MAX_TIMEOUT_MS"] == "240000"
    assert int(env["BASH_MAX_TIMEOUT_MS"]) < 300_000  # < ENGINE_IDLE_TIMEOUT default


def test_bash_timeout_env_configuravel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROBOTO_BASH_DEFAULT_TIMEOUT_MS", "90000")
    monkeypatch.setenv("ROBOTO_BASH_MAX_TIMEOUT_MS", "180000")
    env = _bash_timeout_env()
    assert env["BASH_DEFAULT_TIMEOUT_MS"] == "90000"
    assert env["BASH_MAX_TIMEOUT_MS"] == "180000"


def test_is_max_turns() -> None:
    assert _is_max_turns("error_max_turns", "")
    assert _is_max_turns("error", "Reached maximum number of turns (80)")
    assert not _is_max_turns("error", "some other error")
    assert not _is_max_turns("success", "")


def test_over_token_budget() -> None:
    # #242 Fatia 2: estourou → corta o resume (provável flailing). budget<=0 desliga.
    assert _over_token_budget(100_000, 60_000, 150_000)  # 160k > 150k
    assert not _over_token_budget(80_000, 50_000, 150_000)  # 130k <= 150k
    assert not _over_token_budget(999_999, 999_999, 0)  # budget 0 = desligado
    assert not _over_token_budget(999_999, 999_999, -1)  # budget negativo = desligado


class _Text:
    def __init__(self, text: str) -> None:
        self.text = text


class AssistantMessage:  # nome EXATO: o engine faz type(m).__name__ == "AssistantMessage"
    def __init__(self, content: list[object]) -> None:
        self.content = content


class ResultMessage:
    def __init__(self, session_id: str, subtype: str, result: str = "", usage: dict | None = None):
        self.session_id = session_id
        self.subtype = subtype
        self.result = result
        self.usage = usage or {}


def _fake_sdk(segments: list[list[object]]) -> types.ModuleType:
    """SDK fake: cada chamada de query() emite o próximo 'segmento' de mensagens (simula resume)."""
    mod = types.ModuleType("claude_agent_sdk")
    calls: list[dict] = []

    class ClaudeAgentOptions:
        def __init__(self, **kw: object) -> None:
            self.kw = kw

    async def query(prompt: str, options: object):  # noqa: ANN202
        i = len(calls)
        calls.append({"prompt": prompt, "resume": options.kw.get("resume")})  # type: ignore[attr-defined]
        for m in segments[min(i, len(segments) - 1)]:
            yield m

    mod.ClaudeAgentOptions = ClaudeAgentOptions  # type: ignore[attr-defined]
    mod.query = query  # type: ignore[attr-defined]
    mod._calls = calls  # type: ignore[attr-defined]
    return mod


async def test_resume_on_max_turns_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    seg1 = [
        AssistantMessage([_Text("trabalhando")]),
        ResultMessage("s1", "error_max_turns", "Reached maximum number of turns (80)",
                      {"input_tokens": 100, "output_tokens": 10}),
    ]
    seg2 = [ResultMessage("s1", "success", "", {"input_tokens": 50, "output_tokens": 5})]
    fake = _fake_sdk([seg1, seg2])
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)
    _cli_presente(monkeypatch)  # start() exige o CLI; o CI não o tem (host local tinha → falso-OK)
    eng = ClaudeCodeEngine(max_turns=80, max_resumes=1)
    await eng.start(_spec())
    kinds = [e.kind async for e in eng.events()]
    assert EngineEventKind.FAILED not in kinds  # não falhou — resumiu
    assert EngineEventKind.FINISHED in kinds  # concluiu no 2º segmento
    assert len(fake._calls) == 2  # type: ignore[attr-defined]
    assert fake._calls[1]["resume"] == "s1"  # type: ignore[attr-defined]  # resumiu a sessão


async def test_max_turns_without_resume_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    seg = [ResultMessage("s1", "error_max_turns", "Reached maximum number of turns (80)")]
    fake = _fake_sdk([seg])
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)
    _cli_presente(monkeypatch)
    eng = ClaudeCodeEngine(max_turns=80, max_resumes=0)
    await eng.start(_spec())
    kinds = [e.kind async for e in eng.events()]
    assert EngineEventKind.FAILED in kinds  # sem resume → falha (comportamento antigo)
    assert len(fake._calls) == 1  # type: ignore[attr-defined]


async def test_tokens_expostos_mesmo_na_falha(monkeypatch: pytest.MonkeyPatch) -> None:
    # ANTI-BURN/custo: um run que FALHA (sem FINISHED) ainda expõe os tokens acumulados via as
    # propriedades tokens_in/out → o ciclo grava o custo da falha no llm_call (antes sumia e o
    # driver re-despachava cego). Espelho atualizado no ResultMessage.
    seg = [
        AssistantMessage([_Text("trabalhando")]),
        ResultMessage("s1", "error", "deu ruim", {"input_tokens": 7000, "output_tokens": 300}),
    ]
    fake = _fake_sdk([seg])
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)
    _cli_presente(monkeypatch)
    eng = ClaudeCodeEngine(max_resumes=0)
    await eng.start(_spec())
    assert eng.tokens_in == 0 and eng.tokens_out == 0  # antes de rodar: zerado
    kinds = [e.kind async for e in eng.events()]
    assert EngineEventKind.FINISHED not in kinds  # NÃO concluiu
    assert eng.tokens_in == 7000 and eng.tokens_out == 300  # mas o custo ficou EXPOSTO pro ciclo


def test_accepts_max_tools() -> None:
    # #96: cap de flailing (tool-calls) — modelo fraco loopa a 3.4M tokens → corta mid-stream
    assert ClaudeCodeEngine(max_tools=80)._max_tools == 80
    assert ClaudeCodeEngine()._max_tools == 0  # 0 = sem cap


def test_set_approval_liga_e_desliga_o_gate() -> None:
    """set_approval (#271) seta o callback; None desliga (volta ao fluxo sem gate)."""

    async def _cb(tool: str, args: dict[str, object]) -> object:
        return None

    engine = ClaudeCodeEngine()
    assert engine._approval is None
    engine.set_approval(_cb)  # type: ignore[arg-type]
    assert engine._approval is _cb
    engine.set_approval(None)
    assert engine._approval is None
