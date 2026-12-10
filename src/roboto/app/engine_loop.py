"""Driver do turno do motor (D22) — liga `CodingEngine` ao estado (D23) e à interação humana (D24).

Inicia o motor, registra a **sessão** (mapeando o id nativo — D23), e consome os eventos:
- mensagem/tool: seguem (auditáveis);
- precisa de humano/aprovação: vira uma **interaction** via `request_human_input` (D24), a execução
  entra em `WAITING` e o turno **pausa** (retomar é um próximo `start(resume_session_id=...)` quando
  a resposta chegar);
- concluído: execução vai a `VERIFYING`; falha: `FAILED`.
Determinístico dado o motor (testável com `StubEngine`).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum

from roboto.app.human import request_human_input
from roboto.engines.port import CodingEngine, EngineEvent, EngineEventKind, RunSpec
from roboto.orchestrator.model import Error, InteractionKind, Run, RunState
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

# watchdog: segundos sem NENHUM evento do motor antes de considerar o turno TRAVADO (subprocesso
# morto/pendurado sem FINISHED/FAILED). Sem isto o run fica preso em RUNNING até o lease expirar —
# visto no PoC (o motor morria no "let's commit" e o `async for` pendurava pra sempre).
ENGINE_IDLE_TIMEOUT = float(os.environ.get("ROBOTO_ENGINE_IDLE_TIMEOUT", "300"))

# watchdog de START (bug do conflict órfão): segundos p/ o motor INICIAR (spawn/handshake) antes do
# 1º evento. `guarded_events` só cobre a fase de EVENTOS; se `engine.start()` pendura (stall do
# provedor/ccr no spawn), o turno travava ANTES do heartbeat e pendurava o laço inteiro (run órfão
# em RUNNING, nenhum outro processado). Com o timeout, o start pendurado vira FAILED → retry.
ENGINE_START_TIMEOUT = float(os.environ.get("ROBOTO_ENGINE_START_TIMEOUT", "180"))

_COST_PER_MTOK = 0.4  # custo aprox. Qwen/OpenRouter ($/milhão de tokens) — medir/afinar (L)


def _default_idle_timeout() -> float:
    """Timeout de inatividade efetivo, lido em CALL-TIME: ROBOTO_ENGINE_IDLE_TIMEOUT do os.environ
    (configurável ao vivo — ex.: subir p/ aguentar o backoff de rate-limit da assinatura num issue
    pesado) com fallback na constante do módulo (monkeypatchada em teste)."""
    raw = os.environ.get("ROBOTO_ENGINE_IDLE_TIMEOUT")
    return float(raw) if raw else ENGINE_IDLE_TIMEOUT


def _default_start_timeout() -> float:
    """Timeout de START efetivo (call-time, monkeypatchável): ROBOTO_ENGINE_START_TIMEOUT com
    fallback na constante. Teto p/ o motor iniciar — spawn pendurado além disso vira FAILED."""
    raw = os.environ.get("ROBOTO_ENGINE_START_TIMEOUT")
    return float(raw) if raw else ENGINE_START_TIMEOUT


async def guarded_events(
    events: AsyncIterator[EngineEvent], idle_timeout: float | None = None
) -> AsyncIterator[EngineEvent]:
    """Repassa os eventos do motor com watchdog de INATIVIDADE: se passar `idle_timeout`s sem
    nenhum evento, levanta `TimeoutError` em vez de pendurar o turno. O chamador trata como FAILED,
    então o run sai de RUNNING (destrava o lock por issue e permite retry). `idle_timeout=None` lê
    `ROBOTO_ENGINE_IDLE_TIMEOUT` em call-time (fallback na constante, monkeypatchável em teste)."""
    timeout = _default_idle_timeout() if idle_timeout is None else idle_timeout
    it = events.__aiter__()
    while True:
        try:
            event = await asyncio.wait_for(it.__anext__(), timeout)
        except StopAsyncIteration:
            return
        except TimeoutError:
            # watchdog disparou: FECHA o gerador do motor antes de propagar. Sem o aclose(), o
            # subprocesso do CLI (e o Bash pendurado dentro dele) ficava ÓRFÃO vivo — consumindo
            # cota/rate-limit e, no pior caso, segurando o repo. aclose() joga GeneratorExit no
            # `async for message in query(...)` → o SDK encerra o subprocesso. Best-effort.
            try:
                await it.aclose()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — limpeza best-effort; o FAILED do chamador prevalece
                pass
            raise
        yield event


class TurnOutcome(StrEnum):
    WAITING = "waiting"  # pausou esperando humano
    FINISHED = "finished"  # concluiu (-> verifying)
    COMPLETED = "completed"  # stream terminou sem finished explícito
    FAILED = "failed"


async def _fail_logged(
    store: Store, run: Run, now: datetime, reason: str, *, session_id: int | None = None
) -> None:
    """INVARIANTE DE VISIBILIDADE: todo caminho de FALHA do turno grava o motivo como evento
    ANTES de marcar FAILED. Sem isto o run morre MUDO (zero evento, attempt=0) — o operador vê só
    "failed" sem porquê, e o stall do provedor fica indistinguível de um crash. Best-effort no log
    (se o próprio Store falhar, ainda marcamos FAILED pra destravar o lock por issue)."""
    try:
        await store.append_session_event(
            run.tenant, run.id, "message", now,
            text=f"⚠️ {reason}", session_id=session_id, author="worker",
        )
    except Exception:  # noqa: BLE001 — log best-effort; o set_state abaixo é o que importa
        pass
    await store.set_state(run.id, RunState.FAILED, now)


async def drive_turn(
    engine: CodingEngine,
    store: Store,
    *,
    run: Run,
    chat_id: str,
    now: datetime,
    prompt: str | None = None,
) -> Result[TurnOutcome, Error]:
    spec = RunSpec(
        tenant=run.tenant,
        repo=run.repo,
        workdir=f"/work/{run.repo}",
        prompt=prompt or f"Trabalhe a issue {run.issue_id} do repo {run.repo}.",
        resume_session_id=None,
    )
    # watchdog de START: o spawn/handshake do motor pode pendurar (stall do provedor/ccr) ANTES do
    # 1º evento — fora do alcance do `guarded_events`. Sem timeout aqui, o turno pendurava e travava
    # o laço (run órfão em RUNNING). Estourou → FAILED + Err (destrava + retry).
    try:
        started = await asyncio.wait_for(engine.start(spec), _default_start_timeout())
    except TimeoutError:
        reason = "motor não iniciou no tempo (spawn/handshake pendurado — stall do provedor/ccr?)"
        await _fail_logged(store, run, now, reason)
        return Err(Error("engine", reason))
    if isinstance(started, Err):
        await _fail_logged(store, run, now, f"motor não iniciou: {started.error.message}")
        return Err(started.error)

    session = await store.create_session(run.tenant, run.id, engine.engine, now)
    await store.set_native_session(session.id, started.value, now)
    await store.set_state(run.id, RunState.RUNNING, now)
    # HEARTBEAT de início: marca que o turno começou de fato ANTES do 1º evento do motor. Sem isto,
    # um motor que pendura logo de cara (ex.: stall do provedor) deixa o run RUNNING e MUDO até o
    # watchdog (300s+); com o heartbeat, o feed mostra "iniciado" e o silêncio seguinte é legível.
    await store.append_session_event(
        run.tenant, run.id, "message", now,
        text=f"🔄 motor iniciado (fase={run.agent}); aguardando atividade…",
        session_id=session.id, author="worker",
    )

    try:
        async for event in guarded_events(engine.events()):
            if event.kind is EngineEventKind.MESSAGE and event.text:  # feed ao vivo (Fatia 2)
                await store.append_session_event(
                    run.tenant, run.id, "message", now, text=event.text, session_id=session.id
                )
            elif event.kind is EngineEventKind.TOOL_CALL:
                await store.append_session_event(
                    run.tenant, run.id, "tool_call", now, tool=event.tool, session_id=session.id
                )
            if event.kind in (EngineEventKind.NEEDS_INPUT, EngineEventKind.NEEDS_APPROVAL):
                kind = _interaction_kind(event.kind, event.options)
                prompt = _prompt_for(event)
                await request_human_input(
                    store,
                    tenant=run.tenant,
                    execution_id=run.id,
                    chat_id=chat_id,
                    kind=kind,
                    prompt=prompt,
                    options=event.options,
                    now=now,
                    session_id=session.id,
                )
                return Ok(TurnOutcome.WAITING)
            if event.kind is EngineEventKind.FINISHED:
                # medição de token do MOTOR (D10/L): sem isto, turnos via drive_turn (refine, scope,
                # copilot) apareciam com custo 0 mesmo tendo rodado — só impl/correct eram medidos.
                tin, tout = event.tokens_in, event.tokens_out
                if tin or tout:
                    await store.record_llm_call(
                        tenant=run.tenant,
                        run_id=run.id,
                        provider="openrouter",
                        model=str(engine.engine),
                        tier=run.agent,  # #221: custo por FASE (refine/scope), não "frontier" fixo
                        tokens_in=tin,
                        tokens_out=tout,
                        cost_usd=(tin + tout) / 1_000_000 * _COST_PER_MTOK,
                        now=now,
                    )
                await store.set_state(run.id, RunState.VERIFYING, now)
                return Ok(TurnOutcome.FINISHED)
            if event.kind is EngineEventKind.FAILED:
                reason = event.text or "falha no motor"
                await _fail_logged(
                    store, run, now, f"motor falhou: {reason}", session_id=session.id
                )
                return Err(Error("engine", reason))
    except TimeoutError:
        reason = "motor travado: watchdog de inatividade (sem evento; subprocesso morto/pendurado?)"
        await _fail_logged(store, run, now, reason, session_id=session.id)
        return Err(Error("engine", reason))
    except Exception as exc:  # noqa: BLE001 — INVARIANTE: NENHUMA exceção deixa o run mudo/RUNNING.
        # Ex. real: imagem sem o motor → `events()` faz ImportError do claude_agent_sdk e, sem este
        # catch, a exceção escapava e o run ficava RUNNING pra sempre, sem motivo. Agora: FAILED +
        # motivo no feed, destravando o lock por issue.
        reason = f"erro inesperado no motor: {type(exc).__name__}: {exc}"
        await _fail_logged(store, run, now, reason, session_id=session.id)
        return Err(Error("engine", reason))
    return Ok(TurnOutcome.COMPLETED)


def _interaction_kind(event_kind: EngineEventKind, options: list[str]) -> InteractionKind:
    if event_kind is EngineEventKind.NEEDS_APPROVAL:
        return InteractionKind.APPROVAL
    return InteractionKind.DECISION if options else InteractionKind.QUESTION


def _prompt_for(event: EngineEvent) -> str:
    if event.kind is EngineEventKind.NEEDS_APPROVAL:
        action = f" ({event.tool})" if event.tool else ""
        return f"Aprovar ação{action}? {event.text}".strip()
    return event.text
