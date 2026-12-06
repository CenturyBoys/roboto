"""Modelo do orquestrador (ver docs/design/orquestrador.md). Schema real = migrations/."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    VERIFYING = "verifying"
    DONE = "done"
    FAILED = "failed"
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class GithubEvent:
    """Evento já normalizado (o transporte/validação de assinatura fica fora deste núcleo)."""

    tenant: str
    repo: str
    issue_id: str
    agent: str
    idempotency_key: str
    origin_chat_id: str | None = None  # chat do Telegram que originou (feedback volta pra lá, D30)


@dataclass(frozen=True)
class PrState:
    """Estado de polling de um PR (Trilha B, #166): debounce do gatilho por atividade."""

    last_seen_sha: str
    last_activity_at: datetime
    reviewed_sha: str  # "" = nunca avaliado
    # auto-merge resiliente (#370): a review do fleet APROVOU este PR → o laço de auto-merge pode
    # mergear quando ficar `mergeable=CLEAN` (não assume CI verde no review). `merge_tries` conta as
    # tentativas de merge que falharam (CI pendente etc.) p/ ESCALAR após N em vez de encalhar mudo.
    approved: bool = False
    merge_tries: int = 0


@dataclass(frozen=True)
class Run:
    id: int
    tenant: str
    repo: str
    issue_id: str
    agent: str
    state: RunState
    attempt: int
    idempotency_key: str
    created_at: datetime
    updated_at: datetime
    lease_until: datetime | None = None
    origin_chat_id: str | None = None  # origem p/ ecoar status/pergunta no Telegram (D30)
    next_attempt_at: datetime | None = None  # backoff: só re-elegível a claim quando now >= este


@dataclass(frozen=True)
class MemoryFact:
    """Fato/decisão do second brain (trilha G). Verdade = texto; recall por FTS derivado."""

    id: int
    tenant: str
    kind: str  # decisão | fato | handoff | arquitetura
    ref: str  # issue/PR/épico relacionado (pode ser vazio)
    text: str
    created_at: datetime


@dataclass(frozen=True)
class OutboxItem:
    id: int
    tenant: str
    run_id: int
    kind: str
    payload: dict[str, Any]
    dedup_key: str
    status: str  # pending | sent | dead
    created_at: datetime
    sent_at: datetime | None = None
    attempt: int = 0  # tentativas de envio já feitas (backoff cresce com ele)
    next_attempt_at: datetime | None = None  # só é elegível a envio quando now >= este instante


@dataclass(frozen=True)
class DeadLetter:
    """Item que esgotou as tentativas (Trilha B): guarda contexto p/ diagnóstico e replay manual."""

    id: int
    tenant: str
    source: str  # "effect" | "run"
    ref_id: int  # id do outbox/run original
    kind: str  # kind do efeito, ou agent do run
    payload: dict[str, Any]
    error: str
    attempts: int
    created_at: datetime


class Engine(StrEnum):
    CODEX = "codex"
    CLAUDE_CODE = "claude_code"
    AIDER = "aider"  # motor open-source (litellm): OpenRouter/Anthropic/OpenAI/Ollama, sem subs


class InteractionKind(StrEnum):
    QUESTION = "question"
    DECISION = "decision"
    APPROVAL = "approval"


class InteractionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Session:
    """Sessão de trabalho de um motor de coding para uma execução (=run). D23."""

    id: int
    tenant: str
    execution_id: int
    engine: Engine
    state: str
    created_at: datetime
    updated_at: datetime
    native_session_id: str | None = None
    # hash da config (modelo/tools) que criou a sessão: só retoma sob config igual (#266).
    config_hash: str | None = None


@dataclass(frozen=True)
class Interaction:
    """Pergunta/decisão humana pendente (request_human_input — D24)."""

    id: int
    tenant: str
    execution_id: int
    kind: InteractionKind
    prompt: str
    options: list[str]
    status: InteractionStatus
    created_at: datetime
    session_id: int | None = None
    channel_message_id: str | None = None
    answer: str | None = None
    answered_by: str | None = None
    expires_at: datetime | None = None
    answered_at: datetime | None = None


@dataclass(frozen=True)
class LlmCall:
    """Registro de uso de modelo (D10/L) — tokens/custo por run, p/ medir economia (F)."""

    id: int
    tenant: str
    run_id: int | None
    model: str
    tier: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    at: datetime


@dataclass(frozen=True)
class SessionEvent:
    """Evento legível do motor numa execução — feed ao vivo do cockpit (trilha O, Fatia 2).

    ``kind`` ∈ message (texto do assistente) | tool_call (ferramenta/comando). Ordenado por ``id``.
    """

    id: int
    tenant: str
    execution_id: int
    kind: str
    text: str
    tool: str
    at: datetime
    session_id: int | None = None
    author: str = "worker"  # worker (motor) | system (harness) | human (steer) | manager (futuro)


@dataclass(frozen=True)
class ExecutionPr:
    """PR + diff de uma execução — cache operacional p/ o cockpit (trilha O, Fatia 4)."""

    execution_id: int
    number: int
    url: str
    diff: str
    updated_at: datetime


@dataclass(frozen=True)
class Error:
    """Erro como valor (D1). ``kind`` ∈ db | dispatch | effect | invalid_signature."""

    kind: str
    message: str = ""
