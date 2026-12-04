"""Escada worker→gerente→humano (fatia 1 do épico #322, orquestração autônoma).

Quando o TRABALHADOR (motor barato) esgota as tentativas num gate (ex.: CI local vermelho), antes de
escalar pro HUMANO um GERENTE (motor FORTE, agêntico) pega o estado travado e tenta resolver.
Determinismo-primeiro: o harness decide QUANDO chamar o gerente; o gerente tem liberdade
(ferramentas, mais turnos) pra RESOLVER. Validado na T1 (#330 arenavalendo): o Sonnet resolveu —
typecheck + 224 testes verdes — o que o qwen-coder-30b não fechou (`noUncheckedIndexedAccess`).

O gerente NÃO commita (o harness commita e re-verifica o gate) — quem dá o veredito "resolveu" é o
chamador, re-rodando o CI. Assim o guarda-corpo (não abrir PR vermelho) segue valendo.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from roboto.app.engine_loop import guarded_events
from roboto.engines.port import CodingEngine, EngineEventKind, RunSpec
from roboto.orchestrator.store import Store
from roboto.result import Err

# fábrica do motor-gerente (modelo FORTE) — injetável (runtime constrói; teste passa um fake)
MakeManager = Callable[[], CodingEngine]


def manager_prompt(which: str, red: str, issue_title: str, issue_body: str) -> str:
    """Prompt de supervisor: o trabalhador empacou num gate; resolva o estado travado pela spec.
    Mandato AMPLO de propósito — "deixe o gate verde pela spec", não uma regra por erro (hardcodar
    regra por erro é frágil; o gerente raciocina)."""
    return (
        "You are the SENIOR ENGINEER / MANAGER picking up a task a junior worker could NOT finish. "
        "Resolve it fully. Only hand back to a human if it genuinely needs a human DECISION "
        "(ambiguous requirement, missing access/credential, product call) — a technical failure "
        "you fix yourself.\n\n"
        f"TASK: {issue_title}\n{issue_body}\n\n"
        f"The worker's local check `{which}` is RED after its own attempts and it gave up. "
        f"Output of `{which}`:\n\n{red}\n\n"
        "YOUR JOB:\n"
        f"1. Read the relevant code/tests/docs. Diagnose the ROOT cause of the `{which}` failure.\n"
        "2. Fix the code and/or tests so the check passes, consistent with the task spec and repo "
        "conventions (read any referenced ADR/docs — they are the source of truth). Do NOT weaken "
        "or delete tests just to make it green.\n"
        f"3. VERIFY by running the same check the repo uses for `{which}`. Iterate until GREEN.\n"
        "4. When green, STOP. Do NOT commit or push (the harness commits).\n\n"
        "Write any human-facing text in PORTUGUESE; think and act freely like a senior engineer."
    )


def manager_takeover_prompt(issue_title: str, issue_body: str, failure: str) -> str:
    """Prompt de TAKEOVER: o worker (motor barato) NÃO conseguiu implementar a task — travou/falhou
    ANTES de abrir um PR verde. O gerente (motor forte) assume do zero no workdir e leva até o fim.
    Mandato amplo: implemente a task pela spec; o harness commita/abre o PR depois (não commite)."""
    return (
        "You are the SENIOR ENGINEER / MANAGER taking over a task a junior worker could NOT "
        "finish — it stalled or failed BEFORE producing a working change. Pick it up and "
        "IMPLEMENT it fully.\n\n"
        f"TASK: {issue_title}\n{issue_body}\n\n"
        f"How the worker failed (for context, do not get stuck on it): {failure}\n\n"
        "YOUR JOB:\n"
        "1. Read the relevant code/tests/docs (read any referenced ADR/docs — source of truth).\n"
        "2. Implement the task per the spec and the repo conventions. Write/adjust tests as needed "
        "(never weaken or delete tests just to pass).\n"
        "3. Run the repo's checks (lint/types/tests) and iterate until they pass locally. Keep "
        "each shell command short-lived — do NOT start servers/watchers that block.\n"
        "4. When the change is complete and green, STOP. Do NOT commit or push (harness does).\n"
        "If it genuinely needs a HUMAN decision (ambiguous requirement, missing access) — say so "
        "clearly and stop; a technical problem you solve yourself.\n\n"
        "Write any human-facing text in PORTUGUESE; think and act freely like a senior engineer."
    )


async def run_manager(
    make_manager: MakeManager, *, tenant: str, repo: str, workdir: str, prompt: str,
    idle_timeout: float | None = None,
    store: Store | None = None, execution_id: int | None = None, now: datetime | None = None,
) -> bool:
    """Roda o GERENTE no workdir travado até terminar. `True` se o motor arrancou (NÃO é o veredito
    do gate — quem re-verifica é o chamador, re-rodando o CI). `False` se o motor nem iniciou.

    Se ``store``/``execution_id``/``now`` vierem, PERSISTE os eventos do gerente no feed com
    ``author="manager"`` — assim a Thread mostra o gerente distinto do worker (conversa-frota)."""
    engine = make_manager()
    started = await engine.start(RunSpec(tenant=tenant, repo=repo, workdir=workdir, prompt=prompt))
    if isinstance(started, Err):
        return False
    async for ev in guarded_events(engine.events(), idle_timeout):
        # deixa o gerente editar/rodar/iterar; o watchdog de inatividade corta stall
        if store is not None and execution_id is not None and now is not None:
            if ev.kind is EngineEventKind.MESSAGE and ev.text:
                await store.append_session_event(
                    tenant, execution_id, "message", now, text=ev.text, author="manager"
                )
            elif ev.kind is EngineEventKind.TOOL_CALL:
                await store.append_session_event(
                    tenant, execution_id, "tool_call", now, tool=ev.tool, author="manager"
                )
    return True
