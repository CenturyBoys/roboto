"""Porta de armazenamento + implementação em memória (MVP/testes, sem Postgres).

O ``InMemoryStore`` é determinístico e single-thread (async). A versão Postgres implementa a
mesma ``Store`` depois — a troca é por interface (determinismo primeiro).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Protocol

from roboto.issues.native_store import InMemoryNativeIssueStore, NativeIssueStore
from roboto.orchestrator.model import (
    DeadLetter,
    Engine,
    ExecutionPr,
    GithubEvent,
    Interaction,
    InteractionKind,
    InteractionStatus,
    LlmCall,
    MemoryFact,
    OutboxItem,
    PrState,
    Run,
    RunState,
    Session,
    SessionEvent,
)
from roboto.orchestrator.secretbox import ConfigCipher

# lock por-issue (#165): não rodar 2 runs da MESMA issue — running OU verifying (PR aberto) segura;
# WAITING não (estacionado, o driver re-despacha → senão deadlock, #455).
_ACTIVE_STATES = frozenset({RunState.RUNNING, RunState.VERIFYING})
# WIP (cap de compute, = UI "quantos rodam em paralelo"): SÓ running. VERIFYING (PR aguardando CI/
# merge) e WAITING (estacionado) não usam motor; contá-los travava a frota com PRs presos (#455).
_WIP_STATES = frozenset({RunState.RUNNING})


def interaction_qa_events(prompt: str, answer: str) -> list[tuple[str, str, str]]:
    """Par ``(kind, text, author)`` p/ salvar uma interação RESPONDIDA na timeline como balões: a
    PERGUNTA (balão do agente) + a RESPOSTA (balão humano). Assim a aprovação que o humano fez fica
    no feed contínuo (session_event) e aparece no thread-por-issue, não só no card da execução. Puro
    — os dois stores (InMemory/Postgres) reusam no `answer_interaction`."""
    return [
        ("message", f"🤝 {prompt}", "worker"),
        ("user", answer, "human"),
    ]


class Store(Protocol):
    async def insert_run_if_absent(self, ev: GithubEvent, now: datetime) -> tuple[Run, bool]: ...

    async def claim_next_queued(
        self,
        tenant: str,
        now: datetime,
        lease_seconds: int,
        *,
        agent: str | None = None,
        wip_limit: int = 0,
    ) -> Run | None: ...

    async def set_state(
        self, run_id: int, state: RunState, now: datetime, attempt: int | None = None
    ) -> None: ...

    async def enqueue_effect(
        self,
        tenant: str,
        run_id: int,
        kind: str,
        payload: dict[str, Any],
        dedup_key: str,
        now: datetime,
    ) -> bool: ...

    async def pending_effects(self, limit: int) -> list[OutboxItem]: ...

    async def mark_sent(self, effect_id: int, now: datetime) -> None: ...

    async def defer_effect(
        self, effect_id: int, attempt: int, next_attempt_at: datetime, now: datetime
    ) -> None: ...

    async def dead_letter_effect(self, effect_id: int, error: str, now: datetime) -> None: ...

    async def find_abandoned(self, now: datetime) -> list[Run]: ...

    async def dead_letter_run(self, run_id: int, error: str, now: datetime) -> None: ...

    async def requeue_run_with_backoff(
        self, run_id: int, attempt: int, next_attempt_at: datetime, now: datetime
    ) -> None: ...

    async def list_dead_letter(self, tenant: str) -> list[DeadLetter]: ...

    async def replay_dead_letter(self, dead_letter_id: int, now: datetime) -> bool: ...

    async def create_session(
        self,
        tenant: str,
        execution_id: int,
        engine: Engine,
        now: datetime,
        config_hash: str | None = None,
    ) -> Session: ...

    async def set_native_session(
        self, session_id: int, native_session_id: str, now: datetime
    ) -> None: ...

    async def create_interaction(
        self,
        tenant: str,
        execution_id: int,
        kind: InteractionKind,
        prompt: str,
        options: list[str],
        now: datetime,
        session_id: int | None = None,
        expires_at: datetime | None = None,
    ) -> Interaction: ...

    async def set_interaction_message_id(
        self, interaction_id: int, channel_message_id: str
    ) -> None: ...

    async def get_interaction(self, interaction_id: int) -> Interaction | None: ...

    async def get_interaction_by_message_id(
        self, tenant: str, channel_message_id: str
    ) -> Interaction | None: ...

    async def answer_interaction(
        self, interaction_id: int, answer: str, answered_by: str, now: datetime
    ) -> bool: ...

    async def pending_interactions(self, tenant: str, limit: int) -> list[Interaction]: ...

    async def list_runs(
        self, tenant: str, limit: int, *, offset: int = 0, q: str | None = None
    ) -> list[Run]: ...

    async def get_run(self, run_id: int) -> Run | None: ...

    async def sessions_for_execution(self, execution_id: int) -> list[Session]: ...

    async def interactions_for_execution(self, execution_id: int) -> list[Interaction]: ...

    async def record_llm_call(
        self,
        *,
        tenant: str,
        run_id: int | None,
        provider: str,
        model: str,
        tier: str,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        now: datetime,
    ) -> None: ...

    async def llm_calls(self, tenant: str, limit: int) -> list[LlmCall]: ...

    async def cost_for_execution(self, execution_id: int) -> tuple[int, float]: ...

    async def get_channel_offset(self, tenant: str, channel: str) -> int | None: ...

    async def set_channel_offset(
        self, tenant: str, channel: str, offset: int, now: datetime
    ) -> None: ...

    async def get_pr_state(self, tenant: str, repo: str, pr_number: int) -> PrState | None: ...

    async def set_pr_state(
        self, tenant: str, repo: str, pr_number: int, state: PrState
    ) -> None: ...

    async def remember(
        self, tenant: str, text: str, *, kind: str, ref: str, now: datetime,
        unique_by_ref: bool = False,
    ) -> MemoryFact: ...

    async def recall(self, tenant: str, query: str, limit: int) -> list[MemoryFact]: ...

    async def spend_since(self, tenant: str, since: datetime) -> float: ...

    async def count_runs_by_state(self, tenant: str) -> dict[str, int]: ...

    # nº de runs de um agente p/ um alvo (repo+issue_id) — bound de auto-correção por PR (#233)
    async def count_runs(self, tenant: str, repo: str, issue_id: str, agent: str) -> int: ...

    # tentativas REAIS de correção por PR: igual a count_runs("correct"), mas DESCONTA os runs que
    # NÃO foram tentativa de verdade — morreram em infra (worktree/disco) ou só bateram o próprio
    # cap e escalaram. Não são teimosia, não gastam o cap (#455). = FAILED batendo `infra_markers`.
    async def count_correct_attempts(
        self, tenant: str, repo: str, issue_id: str, *, infra_markers: Sequence[str]
    ) -> int: ...

    async def get_app_config(self) -> dict[str, str]: ...

    async def set_app_config(self, values: dict[str, str], now: datetime) -> None: ...

    async def seed_app_config(self, values: dict[str, str], now: datetime) -> None:
        """SEMEIA defaults: grava só as chaves AUSENTES, nunca sobrescreve as já salvas.

        É o que o boot usa pro `.env` (`settable_from_env`): o env semeia um banco novo, mas o
        `app_config` (cockpit) é a fonte única — uma troca de modelo no cockpit NÃO pode ser
        pisada pelo `.env` a cada restart. Difere de `set_app_config` (UPSERT, usado pelo cockpit).
        """
        ...

    async def append_session_event(
        self,
        tenant: str,
        execution_id: int,
        kind: str,
        now: datetime,
        *,
        text: str = "",
        tool: str = "",
        session_id: int | None = None,
        author: str = "worker",
    ) -> SessionEvent: ...

    async def session_events(
        self, execution_id: int, after_id: int, limit: int
    ) -> list[SessionEvent]: ...

    # thread-por-issue (conversa-frota, fatia 7): eventos de TODOS os runs de uma issue, em ordem
    # cronológica (id global) — refino→impl→review viram UM feed contínuo. execution_id em cada
    # evento marca a fronteira de fase p/ a UI.
    async def issue_events(
        self, tenant: str, issue_id: str, after_id: int, limit: int
    ) -> list[SessionEvent]: ...

    # watchdog de zumbi: o `at` do ÚLTIMO evento do run (liveness do motor); None se nenhum.
    async def last_session_event_at(self, execution_id: int) -> datetime | None: ...

    async def tool_counts_for_execution(self, execution_id: int) -> dict[str, int]: ...

    # RETENÇÃO: (repo, issue_id) distintos que têm texto PODÁVEL (eventos com texto antes do corte).
    async def issues_with_prunable_text(
        self, tenant: str, before: datetime
    ) -> list[tuple[str, str]]: ...

    # RETENÇÃO: zera o `text` dos eventos antigos (< before) dessa issue, mantendo os metadados
    # (kind/tool/at — o esqueleto da thread). Devolve quantos foram podados.
    async def prune_event_text(
        self, tenant: str, repo: str, issue_id: str, before: datetime
    ) -> int: ...

    async def set_execution_pr(
        self, execution_id: int, number: int, url: str, diff: str, now: datetime
    ) -> None: ...

    async def get_execution_pr(self, execution_id: int) -> ExecutionPr | None: ...

    async def execution_prs(self, execution_ids: list[int]) -> dict[int, ExecutionPr]:
        """PRs de VÁRIOS runs numa tacada (map execution_id→PR). Bulk p/ não fazer N queries na
        listagem de execuções (resolve PR→issue-mãe dos runs review/correct). #455"""
        ...

    async def get_breakdown_draft(
        self, tenant: str, repo: str, issue_id: str
    ) -> str | None: ...

    async def set_breakdown_draft(
        self, tenant: str, repo: str, issue_id: str, items_json: str, now: datetime
    ) -> None: ...

    async def delete_breakdown_draft(self, tenant: str, repo: str, issue_id: str) -> None: ...

    async def allow_secret(self, run_id: int, now: datetime) -> None: ...

    async def is_secret_allowed(self, run_id: int) -> bool: ...

    # backend NATIVO de issues (Trilha P, #448): o store expõe o ``NativeIssueStore`` (pg no
    # PostgresStore, dict no InMemory) p/ o ``NativeIssueProvider`` reusar o MESMO pool/estado.
    def native_issue_store(self) -> NativeIssueStore: ...


class InMemoryStore:
    """Store em memória para testes tier-1 e o MVP local."""

    def __init__(self, *, cipher: ConfigCipher | None = None) -> None:
        # cipher opt-in (RNF3): None = app_config em claro (comportamento de hoje); não-None = cifra
        # os valores-segredo ao gravar e decifra ao ler. O resto do store é idêntico.
        self._cipher = cipher
        self._runs: dict[int, Run] = {}
        self._run_by_key: dict[tuple[str, str], int] = {}
        self._effects: dict[int, OutboxItem] = {}
        self._effect_keys: set[tuple[str, str]] = set()
        self._sessions: dict[int, Session] = {}
        self._interactions: dict[int, Interaction] = {}
        self._interaction_by_msg: dict[tuple[str, str], int] = {}
        self._llm_calls: list[LlmCall] = []
        self._channel_cursor: dict[tuple[str, str], int] = {}
        self._pr_state: dict[tuple[str, str, int], PrState] = {}
        self._facts: list[MemoryFact] = []
        self._app_config: dict[str, str] = {}
        self._session_events: list[SessionEvent] = []
        self._execution_prs: dict[int, ExecutionPr] = {}
        self._breakdown_drafts: dict[tuple[str, str, str], str] = {}
        self._secret_allowed: set[int] = set()  # override humano do secret-scan (H), por run
        self._dead_letters: dict[int, DeadLetter] = {}
        self._dl_seq = 0
        self._fact_seq = 0
        self._run_seq = 0
        self._effect_seq = 0
        self._session_seq = 0
        self._interaction_seq = 0
        # backend nativo de issues (Trilha P): uma única instância por store (estado compartilhado).
        self._native_issue_store = InMemoryNativeIssueStore()

    async def insert_run_if_absent(self, ev: GithubEvent, now: datetime) -> tuple[Run, bool]:
        key = (ev.tenant, ev.idempotency_key)
        existing = self._run_by_key.get(key)
        if existing is not None:
            return self._runs[existing], False
        self._run_seq += 1
        run = Run(
            id=self._run_seq,
            tenant=ev.tenant,
            repo=ev.repo,
            issue_id=ev.issue_id,
            agent=ev.agent,
            state=RunState.QUEUED,
            attempt=0,
            idempotency_key=ev.idempotency_key,
            created_at=now,
            updated_at=now,
            origin_chat_id=ev.origin_chat_id,
        )
        self._runs[run.id] = run
        self._run_by_key[key] = run.id
        return run, True

    async def claim_next_queued(
        self,
        tenant: str,
        now: datetime,
        lease_seconds: int,
        *,
        agent: str | None = None,
        wip_limit: int = 0,
    ) -> Run | None:
        # WIP limit / backpressure (J): cap global de runs ATIVOS por tenant. Atingiu o teto → não
        # pega novo (fica QUEUED até abrir vaga). 0 = sem limite. Evita pilha de review a jusante.
        if wip_limit > 0:
            active = sum(
                1 for r in self._runs.values()
                if r.tenant == tenant and r.state in _WIP_STATES
            )
            if active >= wip_limit:
                return None
        # concurrency-lock por (tenant, issue): no máximo 1 run ATIVO por entidade (#165). Dois
        # eventos da mesma issue não rodam em paralelo — o 2º espera o 1º sair do estado ativo.
        busy = {
            (r.tenant, r.issue_id) for r in self._runs.values() if r.state in _ACTIVE_STATES
        }
        for run_id in sorted(self._runs):
            run = self._runs[run_id]
            if (
                run.tenant == tenant
                and run.state == RunState.QUEUED
                and (agent is None or run.agent == agent)
                and (run.next_attempt_at is None or run.next_attempt_at <= now)  # backoff
                and (run.tenant, run.issue_id) not in busy  # concurrency-lock por entidade
            ):
                # lock + reconferir: transição atômica queued -> running
                claimed = replace(
                    run,
                    state=RunState.RUNNING,
                    lease_until=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                )
                self._runs[run_id] = claimed
                return claimed
        return None

    async def set_state(
        self, run_id: int, state: RunState, now: datetime, attempt: int | None = None
    ) -> None:
        run = self._runs[run_id]
        lease = run.lease_until if state == RunState.RUNNING else None
        self._runs[run_id] = replace(
            run,
            state=state,
            updated_at=now,
            attempt=run.attempt if attempt is None else attempt,
            lease_until=lease,
        )

    async def enqueue_effect(
        self,
        tenant: str,
        run_id: int,
        kind: str,
        payload: dict[str, Any],
        dedup_key: str,
        now: datetime,
    ) -> bool:
        key = (tenant, dedup_key)
        if key in self._effect_keys:
            return False
        self._effect_seq += 1
        self._effects[self._effect_seq] = OutboxItem(
            id=self._effect_seq,
            tenant=tenant,
            run_id=run_id,
            kind=kind,
            payload=payload,
            dedup_key=dedup_key,
            status="pending",
            created_at=now,
        )
        self._effect_keys.add(key)
        return True

    async def pending_effects(self, limit: int) -> list[OutboxItem]:
        pending = [
            self._effects[i] for i in sorted(self._effects) if self._effects[i].status == "pending"
        ]
        return pending[:limit]

    async def mark_sent(self, effect_id: int, now: datetime) -> None:
        item = self._effects[effect_id]
        self._effects[effect_id] = replace(item, status="sent", sent_at=now)

    async def defer_effect(
        self, effect_id: int, attempt: int, next_attempt_at: datetime, now: datetime
    ) -> None:
        item = self._effects[effect_id]
        self._effects[effect_id] = replace(item, attempt=attempt, next_attempt_at=next_attempt_at)

    async def dead_letter_effect(self, effect_id: int, error: str, now: datetime) -> None:
        item = self._effects[effect_id]
        self._effects[effect_id] = replace(item, status="dead")
        self._dl_seq += 1
        self._dead_letters[self._dl_seq] = DeadLetter(
            id=self._dl_seq, tenant=item.tenant, source="effect", ref_id=item.id, kind=item.kind,
            payload=item.payload, error=error, attempts=item.attempt + 1, created_at=now,
        )

    async def find_abandoned(self, now: datetime) -> list[Run]:
        return [
            r
            for r in self._runs.values()
            if r.state == RunState.RUNNING and r.lease_until is not None and r.lease_until < now
        ]

    async def dead_letter_run(self, run_id: int, error: str, now: datetime) -> None:
        run = self._runs[run_id]
        self._runs[run_id] = replace(run, state=RunState.FAILED, lease_until=None, updated_at=now)
        self._dl_seq += 1
        self._dead_letters[self._dl_seq] = DeadLetter(
            id=self._dl_seq, tenant=run.tenant, source="run", ref_id=run.id, kind=run.agent,
            payload={"repo": run.repo, "issue_id": run.issue_id}, error=error,
            attempts=run.attempt, created_at=now,
        )

    async def requeue_run_with_backoff(
        self, run_id: int, attempt: int, next_attempt_at: datetime, now: datetime
    ) -> None:
        run = self._runs[run_id]
        self._runs[run_id] = replace(
            run, state=RunState.QUEUED, attempt=attempt, lease_until=None,
            next_attempt_at=next_attempt_at, updated_at=now,
        )

    async def list_dead_letter(self, tenant: str) -> list[DeadLetter]:
        return [d for d in self._dead_letters.values() if d.tenant == tenant]

    async def replay_dead_letter(self, dead_letter_id: int, now: datetime) -> bool:
        dl = self._dead_letters.get(dead_letter_id)
        if dl is None:
            return False
        if dl.source == "effect":
            item = self._effects[dl.ref_id]
            self._effects[dl.ref_id] = replace(
                item, status="pending", attempt=0, next_attempt_at=None, sent_at=None
            )
        else:  # run
            run = self._runs[dl.ref_id]
            self._runs[dl.ref_id] = replace(
                run, state=RunState.QUEUED, attempt=0, lease_until=None,
                next_attempt_at=None, updated_at=now,
            )
        del self._dead_letters[dead_letter_id]
        return True

    async def create_session(
        self,
        tenant: str,
        execution_id: int,
        engine: Engine,
        now: datetime,
        config_hash: str | None = None,
    ) -> Session:
        self._session_seq += 1
        session = Session(
            id=self._session_seq,
            tenant=tenant,
            execution_id=execution_id,
            engine=engine,
            state="active",
            created_at=now,
            updated_at=now,
            config_hash=config_hash,
        )
        self._sessions[session.id] = session
        return session

    async def set_native_session(
        self, session_id: int, native_session_id: str, now: datetime
    ) -> None:
        session = self._sessions[session_id]
        self._sessions[session_id] = replace(
            session, native_session_id=native_session_id, updated_at=now
        )

    async def create_interaction(
        self,
        tenant: str,
        execution_id: int,
        kind: InteractionKind,
        prompt: str,
        options: list[str],
        now: datetime,
        session_id: int | None = None,
        expires_at: datetime | None = None,
    ) -> Interaction:
        self._interaction_seq += 1
        interaction = Interaction(
            id=self._interaction_seq,
            tenant=tenant,
            execution_id=execution_id,
            kind=kind,
            prompt=prompt,
            options=list(options),
            status=InteractionStatus.PENDING,
            created_at=now,
            session_id=session_id,
            expires_at=expires_at,
        )
        self._interactions[interaction.id] = interaction
        return interaction

    async def set_interaction_message_id(
        self, interaction_id: int, channel_message_id: str
    ) -> None:
        interaction = self._interactions[interaction_id]
        self._interactions[interaction_id] = replace(
            interaction, channel_message_id=channel_message_id
        )
        self._interaction_by_msg[(interaction.tenant, channel_message_id)] = interaction_id

    async def get_interaction(self, interaction_id: int) -> Interaction | None:
        return self._interactions.get(interaction_id)

    async def get_interaction_by_message_id(
        self, tenant: str, channel_message_id: str
    ) -> Interaction | None:
        iid = self._interaction_by_msg.get((tenant, channel_message_id))
        return self._interactions[iid] if iid is not None else None

    async def answer_interaction(
        self, interaction_id: int, answer: str, answered_by: str, now: datetime
    ) -> bool:
        interaction = self._interactions[interaction_id]
        if interaction.status is not InteractionStatus.PENDING:
            return False  # 1ª resposta válida vence; demais rejeitadas (§6)
        self._interactions[interaction_id] = replace(
            interaction,
            status=InteractionStatus.ANSWERED,
            answer=answer,
            answered_by=answered_by,
            answered_at=now,
        )
        for kind, text, author in interaction_qa_events(interaction.prompt, answer):
            await self.append_session_event(
                interaction.tenant, interaction.execution_id, kind, now,
                text=text, session_id=interaction.session_id, author=author,
            )
        return True

    async def pending_interactions(self, tenant: str, limit: int) -> list[Interaction]:
        items = [
            self._interactions[i]
            for i in sorted(self._interactions)
            if self._interactions[i].tenant == tenant
            and self._interactions[i].status is InteractionStatus.PENDING
        ]
        return items[:limit]

    async def set_execution_pr(
        self, execution_id: int, number: int, url: str, diff: str, now: datetime
    ) -> None:
        self._execution_prs[execution_id] = ExecutionPr(
            execution_id=execution_id, number=number, url=url, diff=diff, updated_at=now
        )

    async def get_execution_pr(self, execution_id: int) -> ExecutionPr | None:
        return self._execution_prs.get(execution_id)

    async def execution_prs(self, execution_ids: list[int]) -> dict[int, ExecutionPr]:
        return {i: pr for i in execution_ids if (pr := self._execution_prs.get(i)) is not None}

    async def get_breakdown_draft(self, tenant: str, repo: str, issue_id: str) -> str | None:
        return self._breakdown_drafts.get((tenant, repo, issue_id))

    async def set_breakdown_draft(
        self, tenant: str, repo: str, issue_id: str, items_json: str, now: datetime
    ) -> None:
        self._breakdown_drafts[(tenant, repo, issue_id)] = items_json

    async def delete_breakdown_draft(self, tenant: str, repo: str, issue_id: str) -> None:
        self._breakdown_drafts.pop((tenant, repo, issue_id), None)

    async def allow_secret(self, run_id: int, now: datetime) -> None:
        self._secret_allowed.add(run_id)

    async def is_secret_allowed(self, run_id: int) -> bool:
        return run_id in self._secret_allowed

    def native_issue_store(self) -> NativeIssueStore:
        return self._native_issue_store

    async def list_runs(
        self, tenant: str, limit: int, *, offset: int = 0, q: str | None = None
    ) -> list[Run]:
        # q casa por nº da ISSUE OU nº da EXECUÇÃO (o operador digita um número e acha os dois).
        runs = [
            self._runs[i]
            for i in sorted(self._runs, reverse=True)
            if self._runs[i].tenant == tenant
            and (q is None or self._runs[i].issue_id == q or str(self._runs[i].id) == q)
        ]
        return runs[offset : offset + limit]

    async def get_run(self, run_id: int) -> Run | None:
        return self._runs.get(run_id)

    async def sessions_for_execution(self, execution_id: int) -> list[Session]:
        return [
            self._sessions[i]
            for i in sorted(self._sessions)
            if self._sessions[i].execution_id == execution_id
        ]

    async def interactions_for_execution(self, execution_id: int) -> list[Interaction]:
        return [
            self._interactions[i]
            for i in sorted(self._interactions)
            if self._interactions[i].execution_id == execution_id
        ]

    async def record_llm_call(
        self,
        *,
        tenant: str,
        run_id: int | None,
        provider: str,
        model: str,
        tier: str,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        now: datetime,
    ) -> None:
        self._llm_calls.append(
            LlmCall(
                id=len(self._llm_calls) + 1,
                tenant=tenant,
                run_id=run_id,
                model=model,
                tier=tier,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                at=now,
            )
        )

    async def llm_calls(self, tenant: str, limit: int) -> list[LlmCall]:
        return [c for c in self._llm_calls if c.tenant == tenant][:limit]

    async def cost_for_execution(self, execution_id: int) -> tuple[int, float]:
        calls = [c for c in self._llm_calls if c.run_id == execution_id]
        return sum(c.tokens_in + c.tokens_out for c in calls), sum(c.cost_usd for c in calls)

    async def get_channel_offset(self, tenant: str, channel: str) -> int | None:
        return self._channel_cursor.get((tenant, channel))

    async def set_channel_offset(
        self, tenant: str, channel: str, offset: int, now: datetime
    ) -> None:
        self._channel_cursor[(tenant, channel)] = offset

    async def get_pr_state(self, tenant: str, repo: str, pr_number: int) -> PrState | None:
        return self._pr_state.get((tenant, repo, pr_number))

    async def set_pr_state(
        self, tenant: str, repo: str, pr_number: int, state: PrState
    ) -> None:
        self._pr_state[(tenant, repo, pr_number)] = state

    async def remember(
        self, tenant: str, text: str, *, kind: str, ref: str, now: datetime,
        unique_by_ref: bool = False,
    ) -> MemoryFact:
        if unique_by_ref and ref:
            # dedup: mantém só o fato vigente deste (kind, ref) — ex.: perfil de boot não acumula
            self._facts = [
                f for f in self._facts
                if not (f.tenant == tenant and f.kind == kind and f.ref == ref)
            ]
        self._fact_seq += 1
        fact = MemoryFact(
            id=self._fact_seq, tenant=tenant, kind=kind, ref=ref, text=text, created_at=now
        )
        self._facts.append(fact)
        return fact

    async def recall(self, tenant: str, query: str, limit: int) -> list[MemoryFact]:
        terms = [t for t in query.lower().split() if len(t) > 2]
        scored: list[tuple[int, MemoryFact]] = []
        for f in self._facts:
            if f.tenant != tenant:
                continue
            low = f.text.lower()
            score = sum(low.count(t) for t in terms)
            if score:
                scored.append((score, f))
        scored.sort(key=lambda x: (-x[0], -x[1].id))
        return [f for _, f in scored[:limit]]

    async def spend_since(self, tenant: str, since: datetime) -> float:
        return sum(
            c.cost_usd for c in self._llm_calls if c.tenant == tenant and c.at >= since
        )

    async def count_runs_by_state(self, tenant: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self._runs.values():
            if r.tenant == tenant:
                counts[str(r.state)] = counts.get(str(r.state), 0) + 1
        return counts

    async def count_runs(self, tenant: str, repo: str, issue_id: str, agent: str) -> int:
        return sum(
            1
            for r in self._runs.values()
            if r.tenant == tenant
            and r.repo == repo
            and r.issue_id == issue_id
            and r.agent == agent
        )

    async def count_correct_attempts(
        self, tenant: str, repo: str, issue_id: str, *, infra_markers: Sequence[str]
    ) -> int:
        # cap = streak FINAL de falhas NÃO-infra com a MESMA assinatura de erro (#652): erro NOVO a
        # cada tentativa = progresso → reseta. Infra pulada (não conta nem quebra).
        from roboto.app.infra_signals import cap_streak

        corrects = sorted(
            (
                r
                for r in self._runs.values()
                if r.tenant == tenant
                and r.repo == repo
                and r.issue_id == issue_id
                and r.agent == "correct"
            ),
            key=lambda r: r.id,
        )
        runs = [
            (
                r.state.value,
                " ".join(e.text for e in self._session_events if e.execution_id == r.id),
            )
            for r in corrects
        ]
        return cap_streak(runs, tuple(infra_markers))

    async def get_app_config(self) -> dict[str, str]:
        # chokepoint da cifra (RNF3): com cipher, decifra os valores-segredo (claro p/ o chamador);
        # valores legados em claro passam inalterados. Sem cipher, devolve como está.
        raw = dict(self._app_config)
        return self._cipher.unseal(raw) if self._cipher is not None else raw

    async def set_app_config(self, values: dict[str, str], now: datetime) -> None:
        # chokepoint da cifra (RNF3): com cipher, grava os valores-segredo CIFRADOS no dict.
        to_store = self._cipher.seal(values) if self._cipher is not None else values
        self._app_config.update(to_store)

    async def seed_app_config(self, values: dict[str, str], now: datetime) -> None:
        # só as chaves ausentes (setdefault): o banco é a fonte única, o env só semeia o que falta.
        to_store = self._cipher.seal(values) if self._cipher is not None else values
        for key, value in to_store.items():
            self._app_config.setdefault(key, value)

    async def append_session_event(
        self,
        tenant: str,
        execution_id: int,
        kind: str,
        now: datetime,
        *,
        text: str = "",
        tool: str = "",
        session_id: int | None = None,
        author: str = "worker",
    ) -> SessionEvent:
        event = SessionEvent(
            id=len(self._session_events) + 1,
            tenant=tenant,
            execution_id=execution_id,
            kind=kind,
            text=text,
            tool=tool,
            at=now,
            session_id=session_id,
            author=author,
        )
        self._session_events.append(event)
        return event

    async def session_events(
        self, execution_id: int, after_id: int, limit: int
    ) -> list[SessionEvent]:
        items = [
            e
            for e in self._session_events
            if e.execution_id == execution_id and e.id > after_id
        ]
        return items[:limit]

    async def issue_events(
        self, tenant: str, issue_id: str, after_id: int, limit: int
    ) -> list[SessionEvent]:
        run_ids = {
            r.id for r in self._runs.values() if r.tenant == tenant and r.issue_id == issue_id
        }
        items = [
            e for e in self._session_events if e.execution_id in run_ids and e.id > after_id
        ]
        items.sort(key=lambda e: e.id)  # ordem cronológica global = fases em sequência
        return items[:limit]

    async def last_session_event_at(self, execution_id: int) -> datetime | None:
        return max(
            (e.at for e in self._session_events if e.execution_id == execution_id),
            default=None,
        )

    async def tool_counts_for_execution(self, execution_id: int) -> dict[str, int]:
        counts: dict[str, int] = {}
        for e in self._session_events:
            if e.execution_id == execution_id and e.kind == "tool_call" and e.tool:
                counts[e.tool] = counts.get(e.tool, 0) + 1
        return counts

    async def issues_with_prunable_text(
        self, tenant: str, before: datetime
    ) -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []
        for e in self._session_events:
            if e.tenant != tenant or not e.text or e.at >= before:
                continue
            run = self._runs.get(e.execution_id)
            if run is None:
                continue
            key = (run.repo, run.issue_id)
            if key not in seen:
                seen.append(key)
        return seen

    async def prune_event_text(
        self, tenant: str, repo: str, issue_id: str, before: datetime
    ) -> int:
        run_ids = {
            rid for rid, r in self._runs.items()
            if r.tenant == tenant and r.repo == repo and r.issue_id == issue_id
        }
        podados = 0
        for i, e in enumerate(self._session_events):
            if e.execution_id in run_ids and e.text and e.at < before:
                self._session_events[i] = replace(e, text="")
                podados += 1
        return podados
