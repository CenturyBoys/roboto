#!/usr/bin/env python3
"""Architecture Evidence Map — data source.

Builds `portal/data/evidence-map.json` from structured records. Each record is
traceable to real files/symbols in the roboto repo (verified to exist at commit
7589073). Status ∈ IMPLEMENTED|CONFIGURABLE|PLANNED|PROPOSAL. Confidence ∈
CONFIRMED|PARTIAL|UNVERIFIED (independent of status). This module is the single
source (§6.7); the UI (evidence-map.js) is pure presentation.

Run:  python portal/aem_data.py   →   writes data/evidence-map.json
Validate:  python portal/validate.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERIFIED = "2026-12-23"
REPO = "CenturyBoys/roboto"
COMMIT = "7589073"

R = []  # records


def rec(id, name, description, status, confidence, files=None, symbols=None,
        config=None, tests=None, diagrams=None, pages=None,
        depends_on=None, related=None, notes=""):
    R.append({
        "id": id, "name": name, "description": description,
        "status": status, "confidence": confidence,
        "files": files or [], "symbols": symbols or [],
        "config": config or [], "tests": tests or [],
        "diagrams": diagrams or [], "pages": pages or [],
        "depends_on": depends_on or [], "related": related or [],
        "notes": notes, "verified_on": VERIFIED,
    })


def P(label, href):
    return {"label": label, "href": href}


ARCH_PG = P("Arquitetura", "architecture.html")
EXEC_PG = P("Modelo de execução", "execution-model.html")
SEC_PG = P("Segurança e isolamento", "security-isolation.html")
CRED_PG = P("Credenciais e dados", "credentials-data.html")
AGENTS_PG = P("Agentes", "agents.html")
TOOLS_PG = P("Ferramentas", "tools.html")
WF_PG = P("Fluxos", "workflows.html")
BOARD_PG = P("Board de tarefas", "task-board.html")
GIT_PG = P("Integração Git", "git-integration.html")
FAIL_PG = P("Falhas e recuperação", "failure-recovery.html")
PERS_PG = P("Persistência", "persistence-observability.html")
CFG_PG = P("Configuração", "configuration.html")

# =========================================================================
# ARCH — architectural components
# =========================================================================
rec("ARCH-001", "Daemon runtime", "Processo único `python -m roboto`: conecta no Postgres, migra, instala hook anti-coautor, carrega config do banco e sobe o servidor ASGI + todos os laços. Se a config obrigatória falta, sobe em modo setup em vez de morrer.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/runtime.py", "src/roboto/__main__.py"],
    ["main", "_run_daemon", "_run_setup"], ["DATABASE_URL", "CONSOLE_TOKEN"],
    ["tests/test_app.py", "tests/test_preflight.py"], ["DIAG-CONTAINER", "DIAG-BOOT"],
    [ARCH_PG, EXEC_PG], related=["ARCH-002", "CFG-002", "CFG-001"])
rec("ARCH-002", "Laço periódico (scheduler)", "`run_periodic` roda cada tick num intervalo fixo e engole exceções — um tick ruim nunca mata o laço. ~30 laços sobem no boot; um `LoopWatchdog` dumpa stacks se o event loop congela.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/loops.py", "src/roboto/app/loop_watchdog.py", "src/roboto/runtime.py"],
    ["run_periodic", "LoopWatchdog"], ["ROBOTO_LOOP_STALL_SECONDS"],
    ["tests/test_loops.py", "tests/test_loop_watchdog.py"], ["DIAG-BOOT"],
    [EXEC_PG, WF_PG], depends_on=["ARCH-001"], related=["FLOW-013"])
rec("ARCH-003", "Núcleo orquestrador (Run + Store)", "Estado da execução vive na tabela `run` (máquina de estados QUEUED→RUNNING→WAITING/VERIFYING→DONE/FAILED/ABANDONED). O núcleo é determinístico e NUNCA chama LLM. Não existe tabela genérica de steps — 'step' é o `agent` do run.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/orchestrator/model.py", "src/roboto/orchestrator/core.py", "src/roboto/orchestrator/pg_store.py"],
    ["RunState", "Run", "Store", "claim_next_queued", "insert_run_if_absent"], [],
    ["tests/test_orchestrator.py", "tests/test_pg_store.py", "tests/test_process_run.py"], ["DIAG-RUN-STATE"],
    [ARCH_PG, WF_PG, PERS_PG], related=["DATA-001", "ADR-001", "SEC-007"])
rec("ARCH-004", "Abstração de motor de coding", "Porta `CodingEngine` (Protocol): `start(RunSpec)->Result[session_id]`, `events()` (stream de EngineEvent), `respond()`, `interrupt()`. Quatro adapters: Claude Code (default), Codex, Aider, Stub.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/engines/port.py", "src/roboto/engines/claude_code.py", "src/roboto/engines/codex.py", "src/roboto/engines/aider.py", "src/roboto/engines/stub.py"],
    ["CodingEngine", "RunSpec", "EngineEvent", "EngineEventKind", "ClaudeCodeEngine", "CodexEngine", "AiderEngine", "StubEngine"],
    ["ROBOTO_ENGINE"], ["tests/test_engine.py", "tests/test_claude_code_engine.py", "tests/test_codex_engine.py", "tests/test_aider_engine.py"],
    ["DIAG-ENGINE-SEQ", "DIAG-CONTAINER"], [EXEC_PG, AGENTS_PG], related=["ARCH-005", "CFG-003", "INT-004", "TOOL-004"])
rec("ARCH-005", "Driver de turno do motor", "`drive_turn` monta o RunSpec (workdir=/work/<repo>), chama `engine.start` sob timeout, cria a sessão e consome os eventos com watchdog de ociosidade; mapeia MESSAGE/TOOL_CALL→feed, NEEDS_INPUT→WAITING, FINISHED→VERIFYING, FAILED→FAILED.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/engine_loop.py"],
    ["drive_turn", "guarded_events", "TurnOutcome", "_fail_logged"],
    ["ROBOTO_ENGINE_IDLE_TIMEOUT", "ROBOTO_ENGINE_START_TIMEOUT"],
    ["tests/test_engine_loop_visibility.py", "tests/test_engine_loop_watchdog.py"], ["DIAG-ENGINE-SEQ"],
    [EXEC_PG, FAIL_PG], depends_on=["ARCH-004"], related=["FLOW-013", "DATA-002", "FLOW-014"])
rec("ARCH-006", "Ciclo de implementação/PR", "O 'motor de steps' real: reivindica run `impl`, prepara worktree isolado, motor implementa → commit resiliente a hooks → gate de segredos → push → review (≠autor) → VERIFYING se aprovado. Merge é sempre gate humano.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/pr_cycle.py"],
    ["process_pr_run_tick", "run_pr_cycle", "implement", "review", "resilient_commit", "build_pr_body"], [],
    ["tests/test_pr_cycle.py", "tests/test_process_run.py"], ["DIAG-IMPL-FLOW", "DIAG-REVIEW-SEQ"],
    [WF_PG, GIT_PG], depends_on=["ARCH-005", "ARCH-015"], related=["FLOW-002", "AGENT-004", "AGENT-008", "SEC-011", "SEC-006"])
rec("ARCH-007", "Gateway de modelos multi-provedor", "O harness emite as chamadas HTTP de chat (formato OpenAI e Anthropic) para refino/review/chat/juiz. `split_model_ref` lê `<conta>,<modelo>`; sem vírgula → conta OpenRouter padrão. Assinatura (OAuth) é estruturalmente barrada do gateway.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/llm/multi.py", "src/roboto/llm/openai_compat.py", "src/roboto/llm/anthropic.py", "src/roboto/llm/providers.py"],
    ["MultiProviderGateway", "split_model_ref", "ProviderAccount", "ProviderKind", "GATEWAY_KINDS"],
    ["PROVIDER_ACCOUNTS", "OPENROUTER_API_KEY"], ["tests/test_multi_gateway.py", "tests/test_providers.py", "tests/test_provider_errors.py"],
    ["DIAG-MODEL-ROUTING"], [EXEC_PG], related=["ARCH-008", "INT-003", "INT-004", "SEC-009"])
rec("ARCH-008", "Roteamento e right-sizing de modelo", "Três tiers (JUDGE/CHEAP/FRONTIER), cada um resolvendo uma cadeia [override, default] com fallback no mesmo tier. Escada: classificador determinístico → Jev (só promove) → tier forte. Guard: se o juiz == escritor, promove o juiz ao FRONTIER.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/llm/routing.py", "src/roboto/app/tiering.py", "src/roboto/llm/port.py"],
    ["Tier", "DEFAULT_MODELS", "build_routing", "_chain", "classificar_tier", "precisa_forte"],
    ["CHEAP_MODEL", "JUDGE_MODEL", "FRONTIER_MODEL", "ROBOTO_TIER_FILES"],
    ["tests/test_routing.py", "tests/test_tiering.py", "tests/test_jev_guard.py"], ["DIAG-MODEL-ROUTING"],
    [EXEC_PG, AGENTS_PG], depends_on=["ARCH-007"], related=["ADR-008", "ADR-002", "AGENT-012"])
rec("ARCH-009", "Abstração de forge (issue ⊥ PR)", "Duas portas ortogonais: `IssueProvider` (issues) e `PullRequestProvider` (PR/CI = do forge, não do backend de issue). `Forge` é a interseção. `CompositeForge` roteia; invariante: github+github → GithubForge byte-idêntico.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/issues/port.py", "src/roboto/issues/factory.py"],
    ["IssueProvider", "PullRequestProvider", "Forge", "CompositeForge", "build_forge", "build_issue_provider", "build_pr_provider", "Provider"],
    ["ROBOTO_FORGE", "ROBOTO_ISSUE_PROVIDER"], ["tests/test_issue_port.py", "tests/test_issue_factory.py"],
    ["DIAG-FORGE-PORTS"], [BOARD_PG, GIT_PG], related=["ADR-005", "ARCH-010", "INT-001", "INT-002", "INT-006"])
rec("ARCH-010", "Cliente GitHub App", "Todas as operações GitHub via REST/GraphQL com `httpx` (JWT RS256 → installation token, cacheado). NÃO usa o CLI `gh`. Issues/labels/PR/review/merge/mergeable-state/CI-checks.",
    "IMPLEMENTED", "PARTIAL", ["src/roboto/github/app.py", "src/roboto/issues/github_provider.py"],
    ["GithubAppClient", "_installation_token", "GithubForge", "GithubIssueProvider", "GithubPrProvider", "check_failures", "salient_ci_error"],
    ["GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_INSTALLATION_ID", "GITHUB_API_TOKEN"],
    ["tests/test_github_app.py", "tests/test_github_issue_provider.py", "tests/test_github_pr_provider.py"], ["DIAG-FORGE-PORTS"],
    [GIT_PG, BOARD_PG], depends_on=["ARCH-009"], related=["INT-001", "FLOW-011"],
    notes="REST exercitado via httpx.MockTransport; a troca real de JWT/token NÃO é testada em CI (docstring do módulo) → confiança PARCIAL para comportamento contra o forge real.")
rec("ARCH-011", "Backend nativo de issues (Postgres)", "Issues nativas: Postgres é a fonte operacional da verdade; um espelho markdown é write-through auditável (best-effort, erros engolidos). Selecionável por ROBOTO_ISSUE_PROVIDER=native.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/issues/native_store.py", "src/roboto/issues/native_provider.py", "src/roboto/issues/native_mirror.py"],
    ["PgNativeIssueStore", "NativeIssueProvider", "FsIssueMirror", "GitIssueMirror", "render_issue_md"],
    ["ROBOTO_ISSUE_PROVIDER"], ["tests/test_native_provider.py", "tests/test_native_mirror.py"], ["DIAG-ERD-ISSUES"],
    [BOARD_PG, PERS_PG], depends_on=["ARCH-009"], related=["DATA-006"])
rec("ARCH-012", "Console web / ASGI", "Um único app Starlette combina o console (API JSON/SSE) + `/webhook`. Auth por bearer `CONSOLE_TOKEN`; isolamento por tenant em `_owned_run`. Serve o SPA buildado (ou um viewer legado embutido) + PWA. `/healthz` público.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/web/app.py", "src/roboto/web/console.py"],
    ["build_app", "console_routes", "_unauthorized", "_owned_run", "_viewer"],
    ["CONSOLE_TOKEN", "TTYD_BASE"], ["tests/test_console.py", "tests/test_app.py"], ["DIAG-CONTAINER"],
    [ARCH_PG, EXEC_PG], related=["SEC-002", "SEC-007", "ARCH-013", "FLOW-014"])
rec("ARCH-013", "Cockpit React (SPA)", "React 19 + Vite que builda para `src/roboto/web/static` e é servido pelo próprio backend. Consome a API JSON/SSE (SSE via fetch-stream). Multi-conexão (bearer no localStorage). Views Inbox/Frota/Mapa/Configuração; terminal ttyd e VS Code embutidos.",
    "IMPLEMENTED", "PARTIAL", ["web/ui/", "Dockerfile"],
    ["FleetView", "MapaPanel", "ApprovalCard", "AutonomyControl", "VscodeEmbed", "use-event-stream"],
    ["COCKPIT_PORT", "VSCODE_PORT"], ["tests/test_vscode_control.py"], ["DIAG-CONTAINER"],
    [ARCH_PG], depends_on=["ARCH-012"], related=["SEC-012", "FLOW-014"],
    notes="Testes do front (vitest) vivem em web/ui/src/**/*.test.tsx e não rodam no tier-1 do backend; confiança PARCIAL quanto a cobertura automatizada aqui.")
rec("ARCH-014", "Canal Telegram", "Adapter de transporte (long-poll) com allowlist. Conversa→issue com gates de 'ok' explícito; resposta a uma interação (retomada) é chaveada estritamente por `reply_to_message_id`. Aprovações compartilhadas com o console (primeira resposta vence).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/channels/telegram.py", "src/roboto/app/loops.py", "src/roboto/app/inbound.py", "src/roboto/app/human.py"],
    ["poll_tick", "dispatch_inbound", "request_human_input"], ["TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWLIST", "ROBOTO_CHAT_ID"],
    ["tests/test_inbound.py", "tests/test_human.py"], ["DIAG-INTERACTION-SEQ"],
    [ARCH_PG, WF_PG], related=["FLOW-014", "INT-005", "DATA-002"])
rec("ARCH-015", "Workspace: clone e worktrees", "`/work` é volume persistente. Clone full (sem --depth). Cada run roda num worktree git isolado `/work/.worktrees/<repo>/run-<id>` no branch `roboto/run-<id>`, com reapers de órfãos. Token redigido em qualquer erro de git.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/workspace.py"],
    ["ensure_repo_cloned", "ensure_run_worktree", "run_worktree_path", "remove_run_worktree", "reconcile_worktrees", "clone_url", "_redact"],
    ["ROBOTO_WORKTREE_INSTALL", "ROBOTO_FORGE_HOST"], ["tests/test_workspace.py"], ["DIAG-FS-MAP"],
    [EXEC_PG, SEC_PG], related=["SEC-008", "SEC-005", "TOOL-001"])
rec("ARCH-016", "Outbox transacional de efeitos", "Efeitos (notificar Telegram, criar issue) são escritos na mesma transação do estado (`outbox`, idempotente por dedup_key), drenados com backoff e mandados pra dead-letter após 5 tentativas; replay manual.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/orchestrator/core.py", "src/roboto/orchestrator/runner.py", "src/roboto/orchestrator/pg_store.py"],
    ["enqueue_effect", "publish_outbox", "defer_effect", "dead_letter_effect", "RouterPublisher", "replay_dead_letter"], [],
    ["tests/test_effects.py", "tests/test_orchestrator.py"], ["DIAG-OUTBOX"],
    [FAIL_PG, PERS_PG], related=["DATA-003", "ADR-001"])
rec("ARCH-017", "Second brain (memória)", "Fatos/decisões em `memory_fact` com índice FTS (tsvector 'portuguese', GIN). A verdade é a issue/ADR (git); o fact é índice derivado recuperável no contexto do motor (recall_block).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/orchestrator/pg_store.py", "migrations/0005_memory_fact.sql"],
    ["remember", "recall", "memory_fact"], [], ["tests/test_memory.py", "tests/test_fts_bound.py"],
    ["DIAG-ERD-CORE"], [PERS_PG, AGENTS_PG], related=["DATA-007"])
rec("ARCH-018", "Guard de modelo do ccr", "Antes de passar o id do tier forte ao motor, valida contra os modelos registrados no ccr.config; se não registrado, faz fallback e grava o motivo (evita a morte muda de ~3s por `unrecognized_model`). Fail-open; pulado quando a conta bypassa o ccr.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/ccr_models.py"],
    ["registered_models", "pin_or_fallback", "_config_path"], ["CCR_CONFIG", "ROBOTO_STRONG_MODEL"],
    ["tests/test_ccr_models.py"], ["DIAG-MODEL-ROUTING"],
    [EXEC_PG, FAIL_PG], related=["TOOL-004", "ARCH-008"])

# =========================================================================
# FLOW — workflows
# =========================================================================
rec("FLOW-001", "Refinamento de issue", "Transforma texto humano (ou um corpo de issue) numa issue acionável. Dois modos: conversacional (agente CHEAP propõe, humano aprova) e engine-driven (o motor LÊ o repo + pesquisa web e reescreve o corpo entre delimitadores). Nada coda sem DoR.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/refine.py", "src/roboto/app/loops.py", "src/roboto/agents/refiner.py"],
    ["process_refine_tick", "refine_to_issue", "_refine_prompt", "refine", "converse"],
    ["REFINE_MODEL", "REFINE_PERSONA", "TAVILY_API_KEY"], ["tests/test_refine_flow.py", "tests/test_refiner.py"],
    ["DIAG-REFINE-FLOW"], [WF_PG, AGENTS_PG], related=["AGENT-001", "AGENT-002", "AGENT-006", "AGENT-007"])
rec("FLOW-002", "Implementação → PR → review → correção", "Ciclo central: issue pronta vira run `impl` → motor implementa num worktree → PR nasce draft → review (≠autor) → reprova vira run `correct` (re-feed do feedback, com cap) → aprova promove a PR a ready → VERIFYING. Merge humano.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/pr_cycle.py", "src/roboto/app/correction.py"],
    ["run_pr_cycle", "process_pr_run_tick", "process_correct_tick", "correction_cycle"],
    ["ROBOTO_ENGINE_MODEL", "ROBOTO_STRONG_MODEL", "ROBOTO_MAX_CORRECT_ATTEMPTS"],
    ["tests/test_pr_cycle.py", "tests/test_correction.py"], ["DIAG-IMPL-FLOW"],
    [WF_PG, GIT_PG], depends_on=["ARCH-006"], related=["FLOW-003", "AGENT-004", "AGENT-009", "SEC-011"])
rec("FLOW-003", "Code review (reviewer ≠ autor)", "O revisor é sempre outro agente/modelo que o autor (guard determinístico: reviewer==author → bloqueador duro). Review é LÓGICA/DESIGN apenas (lint/tipo/teste/segredo é da CI). Decide com evidência real: código verificado, estado da CI e do conflito.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/review.py", "src/roboto/app/pr_cycle.py"],
    ["revisar_pr", "review_pr_findings", "review_pr_multi", "apply_severity_ladder", "aprovado_por_findings", "ci_blocker_finding", "conflict_blocker_finding", "route_human_blockers"],
    ["ROBOTO_REVIEW_STRATEGY", "JUDGE_MODEL"], ["tests/test_review.py", "tests/test_verify_gate.py"],
    ["DIAG-REVIEW-SEQ"], [WF_PG, AGENTS_PG], depends_on=["FLOW-002"], related=["AGENT-008", "ADR-002", "ADR-003"])
rec("FLOW-004", "Breakdown de épico", "Épico → sub-issues. O LLM só emite ITEM/pontos/DEPENDE; o resto é determinístico: strip_ceremony → fold_research_pairs → fold_dod_phases → normalize_dependencies (linear→DAG fan-in). Gate átomo×épico (is_single_deliverable, borderline→Jev).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/breakdown.py", "src/roboto/app/breakdown_apply.py", "src/roboto/agents/refiner.py"],
    ["breakdown_converse", "run_breakdown_pipeline", "materialize_breakdown", "is_decomposable", "fold_dod_phases", "normalize_dependencies"],
    [], ["tests/test_breakdown.py", "tests/test_breakdown_apply.py", "tests/test_breakdown_converse.py"],
    ["DIAG-BREAKDOWN"], [WF_PG, BOARD_PG], related=["AGENT-005", "AGENT-012", "FLOW-010"])
rec("FLOW-005", "Auto-merge + resolução de conflito", "Tick resiliente: só mexe em PR que a frota aprovou; merge se CLEAN, senão update-branch; escala após 5 tentativas (comentário + Telegram). Conflito (dirty) enfileira run `conflict` — o motor resolve os markers (2 invariantes) e volta pro review, nunca merge cego.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/automerge.py", "src/roboto/app/conflict_resolve.py"],
    ["should_automerge", "process_automerge_tick", "resolve_conflict", "process_conflict_tick", "any_markers_left", "_MAX_TRIES"],
    ["ROBOTO_AUTO_MERGE"], ["tests/test_automerge.py", "tests/test_conflict_resolve.py"],
    ["DIAG-AUTOMERGE"], [WF_PG, GIT_PG, FAIL_PG], related=["SEC-011", "FLOW-003"])
rec("FLOW-006", "Driver (avanço autônomo de épico)", "Caminha os épicos abertos e, por filho, despacha um run; gates no despacho: opt-in por label, readiness (não-pronta→refine, pronta→impl), backoff após N falhas ('needs human'), autonomia/budget/WIP. Idempotente.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/loops.py"],
    ["process_driver_tick"], ["ROBOTO_DRIVER_MAX_FAILS", "ROBOTO_AUTONOMY", "ROBOTO_WIP_LIMIT", "ROBOTO_BUDGET_USD"],
    ["tests/test_epic_driver.py"], ["DIAG-DRIVER"],
    [WF_PG, BOARD_PG], related=["SEC-012", "AGENT-006", "FLOW-009"])
rec("FLOW-007", "Scope (rascunho fundamentado)", "Um run `scope` deixa o motor LER o repo em read-only e produzir um `IssueDraft` fundamentado no código, que vira uma proposta de issue (materializada só com ok humano).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/scope.py"],
    ["run_scope", "process_scope_tick"], [], ["tests/test_scope.py"], ["DIAG-REFINE-FLOW"],
    [WF_PG, AGENTS_PG], related=["AGENT-003", "FLOW-001"])
rec("FLOW-008", "Revert → reopen", "Um run `revert` acha o PR da execução, roda `git revert_range`, abre um PR 'revert:' (merge humano) e REABRE a issue para a frota tentar de novo. Falha em conflito de git.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/revert.py", "src/roboto/app/git_ops.py"],
    ["process_revert_tick", "revert_range"], [], ["tests/test_revert.py"], ["DIAG-RUN-STATE"],
    [WF_PG, GIT_PG], related=["FLOW-010", "TOOL-001"])
rec("FLOW-009", "Fechamento de épico", "Quando os filhos terminam, um tick enfileira um run `epic-review` (motor, não Jev) que LÊ o código e emite veredito; circuit-breaker de follow-ups (máx. 2) evita loop LLM-juiz.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/epic_closing.py"],
    ["process_epic_closing_tick", "parse_conclusion", "act_on_verdict", "MAX_CLOSING_FOLLOWUPS"],
    ["ROBOTO_EPIC_AUTOCLOSE", "ROBOTO_EPIC_MAX_FOLLOWUPS"], ["tests/test_epic_closing.py"], ["DIAG-DRIVER"],
    [WF_PG], related=["AGENT-010", "FLOW-006", "ADR-003"])
rec("FLOW-010", "Graph doctor / self-heal", "Antes do driver, cura o grafo de deps: desbloqueia `status:blocked` obsoleto (deps fechadas), re-ancora órfão de épico fechado (check-before-create), limpa `status:failed` espúrio e ESCALA ciclos (needs-human:cycle). self_heal abre esqueleto p/ dep nomeada sem #N.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/graph_doctor.py", "src/roboto/app/self_heal.py", "src/roboto/app/deps.py"],
    ["process_graph_doctor_tick", "is_stale_block", "_heal_orphans", "_heal_cycles", "find_cycle", "heal_missing_deps", "blocked_by"],
    ["ROBOTO_SELF_HEAL_DEPS"], ["tests/test_graph_doctor.py", "tests/test_self_heal.py", "tests/test_deps.py"],
    ["DIAG-GRAPH-DOCTOR"], [BOARD_PG, WF_PG], related=["AGENT-013", "FLOW-006"])
rec("FLOW-011", "Ingest de webhook → gatilho", "`POST /webhook` verifica HMAC-SHA256 (GitHub) ou token plano (GitLab), normaliza por tipo de evento e dispara agentes: issues:opened→triage, pull_request→review. Opt-in por label; anti-loop p/ eventos do próprio bot; tenant vem do servidor.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/github/webhook.py", "src/roboto/issues/gitlab_webhook.py", "src/roboto/web/app.py"],
    ["verify_signature", "normalize_event", "handle_webhook", "GithubWebhookIngestor", "GitlabWebhookIngestor"],
    ["GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_TOKEN"], ["tests/test_webhook.py", "tests/test_gitlab_webhook.py"],
    ["DIAG-TRIGGERS"], [GIT_PG, WF_PG], related=["SEC-003", "FLOW-012", "INT-001"])
rec("FLOW-012", "Reconcile VERIFYING (polling)", "Sem webhook, runs presos em VERIFYING são reconciliados por polling do PR real: merged→DONE (+fecha issue), fechado-sem-merge→ABANDONED, aberto→fica. Cobre também deadlock de correct/conflict em CI vermelha.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/reconcile.py", "src/roboto/app/pr_poll.py"],
    ["reconcile_verifying", "process_pr_poll_tick", "pr_merged"], ["ROBOTO_PR_POLL_DEBOUNCE"],
    ["tests/test_reconcile.py", "tests/test_pr_poll.py"], ["DIAG-TRIGGERS"],
    [FAIL_PG, GIT_PG], related=["FLOW-011", "DATA-008"])
rec("FLOW-013", "Watchdog de stall + retry", "Camadas: watchdog de ociosidade no motor (fecha o stream), watchdog de zumbi no daemon (RUNNING mudo além do teto → FAILED, ou DONE se já tem PR), e `sweep` que recupera runs com lease expirado (requeue com backoff → dead-letter).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/loops.py", "src/roboto/app/engine_loop.py", "src/roboto/orchestrator/core.py"],
    ["process_stall_watchdog", "guarded_events", "sweep", "find_abandoned", "requeue_run_with_backoff", "dead_letter_run"],
    ["ROBOTO_ZOMBIE_TIMEOUT", "ROBOTO_ENGINE_IDLE_TIMEOUT"], ["tests/test_engine_loop_watchdog.py", "tests/test_retry_policy.py", "tests/test_transient.py"],
    ["DIAG-RETRY"], [FAIL_PG], related=["FLOW-002", "DATA-001"])
rec("FLOW-014", "Interação humana / aprovação", "Quando o motor emite NEEDS_APPROVAL/NEEDS_INPUT, `request_human_input` cria uma `interaction` e para o run em WAITING; a resposta (Telegram ou console) retoma a sessão com um novo `start(resume_session_id)`. Primeira resposta vence.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/human.py", "src/roboto/app/engine_loop.py"],
    ["request_human_input", "InteractionKind"], ["ROBOTO_APPROVAL"], ["tests/test_human.py", "tests/test_interaction.py", "tests/test_approval_gate.py"],
    ["DIAG-INTERACTION-SEQ"], [WF_PG], related=["DATA-002", "ARCH-014", "SEC-012"])

# =========================================================================
# AGENT — agent roles
# =========================================================================
rec("AGENT-001", "Refinador conversacional", "Entrevista o humano (texto/áudio) e emite `PERGUNTA:` ou a issue completa; nunca cria a issue — propõe. Tier CHEAP.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/refiner.py", "src/roboto/app/refine.py"],
    ["REFINE_SYSTEM", "CONVERSE_SYSTEM", "refine", "converse", "IssueDraft"], ["REFINE_MODEL"],
    ["tests/test_refiner.py", "tests/test_refine_flow.py"], ["DIAG-REFINE-FLOW"],
    [AGENTS_PG], related=["FLOW-001", "TOOL-007"])
rec("AGENT-002", "Refinador engine-driven", "Prefixa a persona, manda o motor LER o repo (limite ~10 queries de leitura, preferir code-intel), emitir 4 seções entre delimitadores e citar fontes; sem editar arquivos.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/loops.py", "src/roboto/persona.py"],
    ["_refine_prompt", "anchor_line"], ["REFINE_PERSONA", "ROBOTO_REPO_PERSONAS"], ["tests/test_refine_flow.py", "tests/test_persona.py"],
    ["DIAG-REFINE-FLOW"], [AGENTS_PG], related=["FLOW-001", "TOOL-002", "TOOL-006"])
rec("AGENT-003", "Agente de scope", "Lê o repo read-only e produz um draft fundamentado.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/scope.py"], ["run_scope", "process_scope_tick"], [],
    ["tests/test_scope.py"], [], [AGENTS_PG], related=["FLOW-007"])
rec("AGENT-004", "Agente de implementação", "Dirige o motor de coding com a persona + blocos de contexto injetados pelo harness + regra de escopo mínimo ('senior preguiçoso': só os critérios de aceite, sem arquivos/PR extras).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/pr_cycle.py", "src/roboto/persona.py", "fleet/skills/implement-issue/SKILL.md"],
    ["run_pr_cycle", "base_prompt", "IMPL_PERSONA_DEFAULT"], ["IMPL_PERSONA", "ROBOTO_ENGINE_MODEL", "ROBOTO_REPO_MODELS"],
    ["tests/test_pr_cycle.py", "tests/test_prompt_invariants.py"], ["DIAG-IMPL-FLOW"],
    [AGENTS_PG], depends_on=["ARCH-004"], related=["FLOW-002", "TOOL-003", "ARCH-008"])
rec("AGENT-005", "Agente de breakdown", "LLM CHEAP emite itens/deps; pipeline determinístico right-size e materializa sub-issues encadeando fan-in.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/breakdown.py", "src/roboto/agents/refiner.py", "src/roboto/app/breakdown_apply.py"],
    ["BREAKDOWN_SYSTEM", "breakdown_converse", "materialize_breakdown"], [],
    ["tests/test_breakdown.py", "tests/test_breakdown_apply.py"], ["DIAG-BREAKDOWN"],
    [AGENTS_PG], related=["FLOW-004"])
rec("AGENT-006", "Readiness (DoR estrutural)", "Gate determinístico tier-1 (sem LLM): pronta só se título + corpo com as 4 seções + um `- [ ]` verificável sob 'Critérios de aceite'. `check_issue_size` barra épico (>7 critérios).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/review.py"],
    ["check_issue_readiness", "ReadinessVerdict", "check_issue_size", "_REQUIRED_SECTIONS", "_MAX_ACEITE"], [],
    ["tests/test_review.py"], ["DIAG-REFINE-FLOW"], [AGENTS_PG, BOARD_PG], related=["ADR-001", "FLOW-001"])
rec("AGENT-007", "Juiz semântico de issue", "Tier JUDGE que escala para FRONTIER quando a confiança é baixa; valida a issue além do estrutural (gerador CHEAP ≠ validador JUDGE/FRONTIER).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/agents/review.py"],
    ["review_issue_semantics", "validar_issue_semantica", "IssueReadiness"], ["JUDGE_MODEL", "FRONTIER_MODEL"],
    ["tests/test_review.py"], [], [AGENTS_PG], related=["AGENT-006", "ADR-002"])
rec("AGENT-008", "Revisor de PR", "Dispatcher single/multi-lens (6 lentes em paralelo); emite Findings com escada de severidade; aprova = sem bloqueador. Recebe evidência real (verify, CI, conflito) e roteia bloqueadores humanos para issues needs-human.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/agents/review.py"],
    ["revisar_pr", "review_pr_findings", "review_pr_multi", "Finding", "REVIEW_PR_STRUCT_SYSTEM", "dedupe_findings", "sweep_sibling_sites"],
    ["ROBOTO_REVIEW_STRATEGY"], ["tests/test_review.py", "tests/test_verify_gate.py"], ["DIAG-REVIEW-SEQ"],
    [AGENTS_PG], related=["FLOW-003", "ADR-002", "ADR-003", "TOOL-002"])
rec("AGENT-009", "Agente de correção", "Loop puro implement→review→feedback que re-alimenta os issues do review até aprovar ou bater o cap. Nunca faz merge.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/correction.py"],
    ["correction_cycle"], ["ROBOTO_MAX_CORRECT_ATTEMPTS"], ["tests/test_correction.py", "tests/test_failure_signature.py"],
    ["DIAG-IMPL-FLOW"], [AGENTS_PG], related=["FLOW-002"])
rec("AGENT-010", "Agente de fechamento de épico", "Run `epic-review` que lê o código e decide fechar o épico; não é o Jev (é o motor agêntico).",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/epic_closing.py"],
    ["process_epic_closing_tick", "parse_conclusion"], ["ROBOTO_EPIC_AUTOCLOSE"], ["tests/test_epic_closing.py"],
    [], [AGENTS_PG], related=["FLOW-009"])
rec("AGENT-011", "Gerente (resgate autônomo)", "Motor forte one-shot que resgata uma falha de impl antes do FAILED (ou conserta CI vermelha fixável). Não commita (o harness commita e re-verifica a CI). Eventos marcados author=manager. Desligado se ROBOTO_MANAGER_MODEL vazio.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/manager.py", "src/roboto/app/pr_cycle.py"],
    ["run_manager", "manager_prompt", "manager_rescue_to_pr", "MakeManager"], ["ROBOTO_MANAGER_MODEL"],
    ["tests/test_manager.py"], ["DIAG-RETRY"], [AGENTS_PG, FAIL_PG], related=["FLOW-013", "SEC-012"])
rec("AGENT-012", "Jev (decisor System-One)", "Decisor estruturado (decision:bool, confidence, reason) sempre em degrau-2: o determinístico decide primeiro, o Jev só PROMOVE (tier, right-size de épico, criticidade de pesquisa). Erro → fallback determinístico. Desligado se JEV_MODEL vazio.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/llm/jev.py", "src/roboto/llm/decide.py", "src/roboto/app/tiering.py", "src/roboto/app/epic_signal.py"],
    ["JevDecider", "Decider", "Decision", "precisa_forte", "assess_epic"], ["JEV_MODEL"],
    ["tests/test_jev.py", "tests/test_jev_guard.py"], ["DIAG-MODEL-ROUTING"],
    [AGENTS_PG], related=["ARCH-008", "ADR-008"])
rec("AGENT-013", "Graph doctor (agente determinístico)", "Quatro curas determinísticas best-effort no grafo de issues; escala ciclos em vez de apagar arestas. Determinístico (não LLM).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/graph_doctor.py"],
    ["process_graph_doctor_tick", "pick_live_epic", "wire_epic"], [], ["tests/test_graph_doctor.py"],
    ["DIAG-GRAPH-DOCTOR"], [AGENTS_PG, BOARD_PG], related=["FLOW-010", "ADR-001"])

# =========================================================================
# TOOL — tools
# =========================================================================
rec("TOOL-001", "SubprocessGit", "Todas as operações git como subprocesso real (cwd=workdir) com timeout que mata+ceifa o processo (anti-zumbi). Checagem de erro combina stdout+stderr; checkout que libera worktree; redação de token.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/git_ops.py"],
    ["SubprocessGit", "GitError", "_git_checked", "merge_base_into_head", "strip_coauthors", "revert_range"],
    ["ROBOTO_GIT_TIMEOUT"], ["tests/test_git_ops.py"], ["DIAG-FS-MAP"],
    [GIT_PG, TOOLS_PG], related=["ARCH-015", "SEC-005"])
rec("TOOL-002", "code-intel (MCP)", "Servidor MCP externo de operações semânticas de código (document_symbols, find_references, blast_radius, validate_build). O harness o CHAMA (verify/net_delta); não se conta com o modelo escolher. Injetado no review/impl.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/app/pr_cycle.py", "docs/TOOLS.md"],
    ["code_intel_brief", "symbols_directive", "verify_findings"], ["ROBOTO_CODE_INTEL"],
    ["tests/test_code_intel_brief.py", "tests/test_code_intel_refs.py", "tests/test_verify.py"], [],
    [TOOLS_PG], related=["AGENT-008", "AGENT-004"],
    notes="É um binário/servidor MCP externo ao repo; o código aqui só o invoca e consome o resultado. Comportamento do servidor em si não é testado neste repo.")
rec("TOOL-003", "Fleet skills", "5 skills (refine-issue, validate-readiness, implement-issue, open-pr, review-pr) em `fleet/skills/`. O container symlinka para ~/.claude/skills e o CLI auto-descobre por frontmatter; rodam no repo-alvo.",
    "IMPLEMENTED", "CONFIRMED", ["fleet/skills/implement-issue/SKILL.md", "fleet/skills/review-pr/SKILL.md", "fleet/skills/refine-issue/SKILL.md", "src/roboto/app/repo_discovery.py", "src/roboto/app/pr_cycle.py"],
    ["discover_repo_skills", "skills_block"], [], ["tests/test_mcp_config.py"], [],
    [TOOLS_PG, AGENTS_PG], related=["AGENT-004"])
rec("TOOL-004", "ccr (claude-code-router)", "Router local (porta 3456) que o CLI Claude Code usa para falar com OpenRouter. Sobe só se presente + OPENROUTER_API_KEY. O Python não proxia pelo ccr — só lê o config dele para validar ids (ARCH-018).",
    "CONFIGURABLE", "CONFIRMED", ["docker/engine-entrypoint.sh", "docker/ccr.config.json", "src/roboto/app/ccr_models.py"],
    ["registered_models"], ["OPENROUTER_API_KEY", "ROBOTO_CCR_BASE_URL", "ROBOTO_CCR_AUTH_TOKEN", "CCR_CONFIG"],
    ["tests/test_ccr_models.py"], ["DIAG-MODEL-ROUTING"], [EXEC_PG, TOOLS_PG], related=["ARCH-018", "INT-003"])
rec("TOOL-005", "Playwright MCP", "Browser Chromium + @playwright/mcp instalados na imagem (path compartilhado world-readable) para o motor exercitar UI do repo-alvo. Preflight checa o Chromium.",
    "CONFIGURABLE", "PARTIAL", ["Dockerfile", "src/roboto/runtime.py"], ["_probe_chromium"], ["PLAYWRIGHT_BROWSERS_PATH"],
    ["tests/test_preflight.py"], [], [TOOLS_PG], related=["SEC-013"],
    notes="Presença na imagem e probe CONFIRMADOS; uso efetivo pelo motor depende do que a issue/skill pede — não exercitado em teste do harness.")
rec("TOOL-006", "Tavily (busca web)", "Busca web para o refino fundamentar decisões, via MCP least-privilege; harness-driven (o modelo fraco não auto-usa MCP).",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/app/web_research.py", "src/roboto/app/refine.py"], ["needs_research", "research_block"], ["TAVILY_API_KEY"],
    ["tests/test_web_research.py"], [], [TOOLS_PG], related=["FLOW-001"],
    notes="Integração com serviço externo (Tavily) via MCP; não exercitada contra a API viva em teste do harness — PARCIAL.")
rec("TOOL-007", "STT (transcrição)", "Porta `Transcriber` (Whisper) para transformar áudio do Telegram em texto antes do refino. Áudio→texto, não é roteamento de LLM.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/llm/stt.py"], ["WhisperTranscriber"], ["STT_API_KEY", "STT_BASE_URL"],
    [], [], [TOOLS_PG], related=["AGENT-001"],
    notes="Transcrição via serviço externo (Whisper); não exercitada contra a API viva em teste do harness — PARCIAL.")
rec("TOOL-008", "Secret scan", "Varredura determinística sobre o diff local ANTES do push; vazamento bloqueia o push (auto-fix limitado, override humano auditado em `secret_override`).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/secret_scan.py", "src/roboto/app/live_secret_allowlist.py"],
    ["scan_diff", "LiveSecretAllowlist"], ["SECRET_SCAN_ALLOWLIST"],
    ["tests/test_secret_scan.py", "tests/test_secret_allowlist.py", "tests/test_secret_override.py"], [],
    [SEC_PG, TOOLS_PG], related=["SEC-006", "DATA-009"])

# =========================================================================
# SEC — security / isolation / trust boundaries
# =========================================================================
rec("SEC-001", "Container não-root", "O daemon e o motor rodam como o usuário `roboto` (não-root). Isso permite `bypassPermissions` no Claude Code sem ser root; browsers do Playwright ficam num path world-readable.",
    "IMPLEMENTED", "CONFIRMED", ["Dockerfile", "docker/engine-entrypoint.sh"], ["useradd", "USER roboto"], [],
    [], ["DIAG-TRUST"], [SEC_PG, EXEC_PG], related=["SEC-013", "SEC-010"])
rec("SEC-002", "Auth do console (bearer)", "A API do console exige `Authorization: Bearer <CONSOLE_TOKEN>`; sem/errado → 401 (`_unauthorized`). `/healthz` é público. Em modo setup, o save exige o mesmo bearer.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/web/app.py", "src/roboto/web/setup.py"],
    ["_unauthorized", "CONSOLE_TOKEN"], ["CONSOLE_TOKEN"], ["tests/test_console.py", "tests/test_setup.py"],
    ["DIAG-TRUST", "DIAG-CRED-FLOW"], [SEC_PG], related=["ARCH-012", "CFG-007"])
rec("SEC-003", "Verificação de webhook", "GitHub: HMAC-SHA256 do corpo cru contra `X-Hub-Signature-256` com `GITHUB_WEBHOOK_SECRET`, comparação constante → 401 se falha. GitLab: token plano `X-Gitlab-Token` (secret vazio = fail-closed).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/github/webhook.py", "src/roboto/issues/gitlab_webhook.py"],
    ["verify_signature", "hmac.compare_digest"], ["GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_TOKEN"],
    ["tests/test_webhook.py", "tests/test_gitlab_webhook.py"], ["DIAG-TRUST"],
    [SEC_PG, GIT_PG], related=["FLOW-011"])
rec("SEC-004", "Cifra de config (Fernet, opt-in)", "`ConfigCipher` (Fernet, prefixo enc:v1:) cifra só as chaves de `SECRET_KEYS` no `app_config`. Chave de env `ROBOTO_SECRET_KEY`; ausente → texto plano (legado byte-idêntico). Chokepoint em get/set_app_config.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/orchestrator/secretbox.py"],
    ["ConfigCipher", "seal", "unseal", "SECRET_KEYS"], ["ROBOTO_SECRET_KEY"],
    ["tests/test_secretbox.py"], ["DIAG-CRED-FLOW"], [SEC_PG, CRED_PG], related=["DATA-005", "CFG-001"])
rec("SEC-005", "Redação de token", "Qualquer saída de erro de git/clone/install passa por `_redact` que remove o token embutido na URL antes de logar.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/workspace.py", "src/roboto/app/secret_scan.py"],
    ["_redact", "clone_url"], [], ["tests/test_workspace.py", "tests/test_secret_scan.py"], ["DIAG-CRED-FLOW"],
    [SEC_PG, CRED_PG], related=["ARCH-015", "TOOL-001"])
rec("SEC-006", "Gate de secret-scan + allowlist/override", "Varredura no diff antes do push; bloqueio com auto-fix limitado; allowlist humana (sempre redigida) e override por-run auditado.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/pr_cycle.py", "src/roboto/app/live_secret_allowlist.py"],
    ["_guard_secrets", "allow_secret"], ["SECRET_SCAN_ALLOWLIST"],
    ["tests/test_secret_scan.py", "tests/test_secret_override.py"], [], [SEC_PG], related=["TOOL-008", "DATA-009"])
rec("SEC-007", "Isolamento por tenant", "`tenant TEXT` em quase toda tabela; o console filtra por `_owned_run`; o tenant vem do servidor/config, nunca do payload do webhook. Um processo = um tenant.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/web/app.py", "src/roboto/web/console.py", "migrations/0001_init.sql"],
    ["_owned_run", "tenant"], ["ROBOTO_TENANT"], ["tests/test_console.py", "tests/test_pg_store.py"],
    ["DIAG-TRUST", "DIAG-ERD-CORE"], [SEC_PG, PERS_PG], related=["ARCH-003", "DATA-001"])
rec("SEC-008", "Isolamento por worktree", "Cada run roda num worktree git próprio no branch `roboto/run-<id>`, evitando colisão entre runs concorrentes no mesmo clone. Gated pela presença do token.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/workspace.py", "src/roboto/app/pr_cycle.py"],
    ["ensure_run_worktree", "run_worktree_path"], [], ["tests/test_workspace.py"], ["DIAG-FS-MAP"],
    [SEC_PG, EXEC_PG], related=["ARCH-015"])
rec("SEC-009", "Seat OAuth da assinatura", "A assinatura (OAuth) é estruturalmente barrada do gateway (só serve o motor). Um único seat; login concorrente revoga. Refresh automático escreve o novo token de volta. Volume `bot_claude` isola a linhagem OAuth da sua máquina.",
    "IMPLEMENTED", "PARTIAL", ["src/roboto/engines/auth.py", "src/roboto/app/token_sync.py", "src/roboto/app/claude_login.py", "docker-compose.yml"],
    ["resolve_engine_auth", "bypasses_ccr", "sync_subscription_token"],
    ["CLAUDE_CODE_OAUTH_TOKEN", "ROBOTO_OAUTH_TOKEN_URL", "ROBOTO_CLAUDE_CREDENTIALS_FILE"],
    ["tests/test_engine_auth.py", "tests/test_token_sync.py", "tests/test_claude_login.py"], ["DIAG-CRED-FLOW"],
    [SEC_PG, CRED_PG], related=["INT-004", "ARCH-007"],
    notes="Troca/rotação real do OAuth contra o endpoint vivo é passo humano; testada com fetch injetado. Confiança PARCIAL para o fluxo ponta-a-ponta.")
rec("SEC-010", "Exposição do socket Docker (risco)", "`/var/run/docker.sock` do host é montado no container `app` para subir serviços de CI do alvo como containers irmãos. Montar o socket dá, na prática, controle equivalente a root no host — fronteira de confiança relevante.",
    "IMPLEMENTED", "CONFIRMED", ["docker-compose.yml", "docker/engine-entrypoint.sh"],
    ["/var/run/docker.sock", "group_add", "DOCKER_GID"], [], [], ["DIAG-TRUST", "DIAG-CONTAINER"],
    [SEC_PG, EXEC_PG], related=["SEC-001", "INT-007"],
    notes="Documentado como propriedade real de execução (não como isolamento seguro). É um ponto de atenção de segurança — ver Limitações.")
rec("SEC-011", "Gate humano de merge (D7)", "Merge/deploy/mudança de credencial/ação destrutiva nunca sem gate humano. PR nasce draft e só vira ready quando o review aprova; o merge final é humano (ou auto-merge explicitamente ligado, que ainda assim só toca PR aprovado).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/pr_cycle.py", "src/roboto/app/automerge.py", "AGENTS.md"],
    ["mark_pr_ready", "should_automerge"], ["ROBOTO_AUTO_MERGE"], ["tests/test_automerge.py", "tests/test_pr_cycle.py"],
    ["DIAG-IMPL-FLOW"], [SEC_PG, WF_PG], related=["ADR-004", "FLOW-005"])
rec("SEC-012", "Autonomia + kill-switch de budget", "Três réguas de autonomia (careful/normal/free) configuráveis; o guard de budget vira a autonomia para `careful` (sem novos despachos) quando o gasto do mês cruza o teto. Gate por-ação e gerente são coisas distintas.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/runtime.py", "src/roboto/app/budget.py"],
    ["_run_budget_guard", "assess"], ["ROBOTO_AUTONOMY", "ROBOTO_BUDGET_USD", "ROBOTO_APPROVAL"],
    ["tests/test_budget.py", "tests/test_approval_gate.py"], ["DIAG-DRIVER"],
    [SEC_PG, CFG_PG], related=["FLOW-006", "AGENT-011"])
rec("SEC-013", "Motor com bypassPermissions (risco)", "O motor Claude Code roda com permissões amplas (não-root, mas sem gate por-ação nos modos codex/aider = full-auto). Código gerado por agente executa no container com acesso a /work, rede e socket docker.",
    "IMPLEMENTED", "PARTIAL", ["src/roboto/engines/claude_code.py", "src/roboto/engines/capabilities.py"],
    ["ClaudeCodeEngine", "CAPABILITIES"], ["ROBOTO_APPROVAL", "ROBOTO_ENGINE"], ["tests/test_approval_guard.py", "tests/test_tool_policy.py"],
    ["DIAG-TRUST"], [SEC_PG], related=["SEC-010", "SEC-001"],
    notes="Gate por-ação só existe no engine claude_code; codex/aider rodam full-auto. O isolamento é do container/OS, não do harness — ver Limitações.")

# =========================================================================
# DATA — data models
# =========================================================================
rec("DATA-001", "Tabela run (execução)", "A entidade de execução. Colunas: state, attempt, lease_until, idempotency_key, next_attempt_at, agent, issue_id, repo. UNIQUE(tenant, idempotency_key). É o hub: event/outbox/llm_call/session/interaction/pr apontam pra ela.",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0001_init.sql", "migrations/0009_dead_letter_and_backoff.sql"],
    ["run", "run_state_idx"], [], ["tests/test_pg_store.py", "tests/test_migrate.py"], ["DIAG-ERD-CORE", "DIAG-RUN-STATE"],
    [PERS_PG], related=["ARCH-003", "SEC-007"])
rec("DATA-002", "session / session_event / interaction", "A sessão do motor (execution_id→run, native_session_id, config_hash); o feed vivo append-only (SSE, author worker/system/human/manager); a interação humana pendente (kind, options, status, channel_message_id).",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0002_session_interaction.sql", "migrations/0007_session_event.sql", "migrations/0014_session_event_author.sql"],
    ["session", "session_event", "interaction"], [], ["tests/test_interaction.py", "tests/test_session_event_author.py"],
    ["DIAG-ERD-CORE"], [PERS_PG], related=["ARCH-005", "FLOW-014", "DATA-010"])
rec("DATA-003", "outbox / dead_letter", "Efeitos exactly-once (status pending/sent/dead, attempt, next_attempt_at, UNIQUE dedup_key) e a fila de itens esgotados para replay (source effect|run).",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0001_init.sql", "migrations/0009_dead_letter_and_backoff.sql"],
    ["outbox", "dead_letter"], [], ["tests/test_effects.py"], ["DIAG-OUTBOX"],
    [PERS_PG, FAIL_PG], related=["ARCH-016"])
rec("DATA-004", "llm_call (auditoria)", "Auditoria de custo/observabilidade por chamada: provider, model, tier, tokens_in/out, cost_usd, latency_ms, prompt_version, confidence, outcome.",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0001_init.sql"], ["llm_call"], [], ["tests/test_env_metrics.py"],
    ["DIAG-ERD-CORE"], [PERS_PG], related=["ARCH-007"],
    notes="O custo gravado pelo motor usa _COST_PER_MTOK=0.4 fixo e provider literal 'openrouter' no caminho do motor — ver Limitações.")
rec("DATA-005", "app_config", "Fonte única da config operacional (PK key, value, updated_at). Semeada do .env no boot; a tela de setup grava aqui; chaves sensíveis cifradas opt-in (Fernet).",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0006_app_config.sql", "src/roboto/config.py"],
    ["app_config", "SETTABLE_KEYS", "BOOTSTRAP_KEYS"], [], ["tests/test_config.py", "tests/test_setup.py"],
    ["DIAG-CRED-FLOW"], [PERS_PG, CFG_PG], related=["CFG-001", "SEC-004"])
rec("DATA-006", "Tabelas de issue nativa", "issue (PK tenant,repo,number), issue_label, issue_assignee, issue_comment, issue_edge (grafo: depends_on|child_of|epic), issue_seq (contador serial). Postgres = verdade; md é espelho.",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0016_native_issues.sql"],
    ["issue", "issue_edge", "issue_seq", "issue_label"], [], ["tests/test_native_provider.py"], ["DIAG-ERD-ISSUES"],
    [PERS_PG, BOARD_PG], related=["ARCH-011"])
rec("DATA-007", "memory_fact (FTS)", "Índice de second brain: kind, ref, text + coluna `fts` tsvector gerada (portuguese), índice GIN.",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0005_memory_fact.sql"], ["memory_fact", "fts"], [],
    ["tests/test_memory.py", "tests/test_fts_bound.py"], ["DIAG-ERD-CORE"], [PERS_PG], related=["ARCH-017"])
rec("DATA-008", "pr_review_state / execution_pr", "Estado de polling/aprovação do PR (last_seen_sha, reviewed_sha, approved, merge_tries) e o cache de PR+diff por run para o cockpit.",
    "IMPLEMENTED", "CONFIRMED", ["migrations/0010_pr_review_state.sql", "migrations/0015_pr_automerge.sql", "migrations/0008_execution_pr.sql"],
    ["pr_review_state", "execution_pr"], [], ["tests/test_pr_poll.py", "tests/test_automerge.py"], ["DIAG-ERD-CORE"],
    [PERS_PG, GIT_PG], related=["FLOW-005", "FLOW-012"])
rec("DATA-009", "breakdown_draft / secret_override", "Rascunho editável do breakdown de épico (1 linha/épico) e o override humano de falso-positivo do secret-scan (1 linha/run, auditado).",
    "IMPLEMENTED", "PARTIAL", ["migrations/0011_breakdown_draft.sql", "migrations/0012_secret_override.sql"],
    ["breakdown_draft", "secret_override"], [], ["tests/test_breakdown_draft.py", "tests/test_secret_override.py"], [],
    [PERS_PG], related=["FLOW-004", "SEC-006"],
    notes="A deleção do breakdown_draft ao materializar/descartar é afirmada por comentário, mas o call site não foi lido — PARCIAL.")
rec("DATA-010", "Retenção de session_event", "Única retenção comprovada: um tick a cada 6h ZERA o `text` de eventos antigos de issues FECHADAS (mantém kind/tool/at). Não deleta linhas. Demais tabelas não têm TTL/retenção comprovada.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/retention.py"],
    ["process_retention_tick", "prune_event_text", "issues_with_prunable_text"], ["ROBOTO_RETENTION_DAYS"],
    ["tests/test_retention.py"], [], [PERS_PG, CRED_PG], related=["DATA-002"],
    notes="Não há evidência de retenção/deleção automática para run, llm_call, outbox, interaction, memory_fact ou issues nativas.")

# =========================================================================
# INT — external integrations
# =========================================================================
rec("INT-001", "GitHub (REST/GraphQL)", "GitHub App (JWT→installation token) via httpx; issues/PR/review/merge/CI-checks. Webhook de entrada (HMAC). Default do forge.",
    "IMPLEMENTED", "PARTIAL", ["src/roboto/github/app.py", "src/roboto/github/webhook.py"],
    ["GithubAppClient"], ["GITHUB_API_TOKEN", "GITHUB_APP_ID", "GITHUB_WEBHOOK_SECRET"],
    ["tests/test_github_app.py"], ["DIAG-DATAFLOW", "DIAG-FORGE-PORTS"], [GIT_PG], related=["ARCH-010", "FLOW-011"],
    notes="REST exercitado via httpx.MockTransport; troca real de JWT/token contra o GitHub vivo não roda em CI — PARCIAL.")
rec("INT-002", "GitLab (forge)", "GitLab REST v4 como PullRequestProvider (PR→MR, pipeline→CI). Selecionável por ROBOTO_FORGE=gitlab; fail-fast se faltar GITLAB_TOKEN.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/issues/gitlab_forge.py", "src/roboto/issues/gitlab_webhook.py"],
    ["GitlabForge", "GitlabHttpClient", "_pipeline_verdict"], ["GITLAB_TOKEN", "GITLAB_HOST", "GITLAB_WEBHOOK_TOKEN"],
    ["tests/test_gitlab_forge.py", "tests/test_gitlab_webhook.py"], ["DIAG-FORGE-PORTS"],
    [GIT_PG], related=["ARCH-009"], notes="Validação ao vivo contra GitLab real é passo humano; Pipeline Hook (push→CI) é TODO. PARCIAL.")
rec("INT-003", "OpenRouter", "Gateway OpenAI-compatível padrão (conta default) e provider do ccr. Também base do Jev. Cap de max_tokens para não estourar a reserva de crédito.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/llm/openai_compat.py", "src/roboto/llm/multi.py", "docker/ccr.config.json"],
    ["complete_once", "MultiProviderGateway"], ["OPENROUTER_API_KEY", "ROBOTO_MAX_TOKENS"],
    ["tests/test_multi_gateway.py", "tests/test_providers.py"], ["DIAG-MODEL-ROUTING"], [EXEC_PG], related=["ARCH-007", "TOOL-004"])
rec("INT-004", "Anthropic (API + assinatura OAuth)", "Duas formas: API direta (ANTHROPIC_API_KEY, serve gateway e motor) e assinatura OAuth (CLAUDE_CODE_OAUTH_TOKEN, só motor). O prefixo do id de modelo escolhe a conta.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/llm/anthropic.py", "src/roboto/engines/auth.py", "src/roboto/llm/providers.py"],
    ["complete_once", "resolve_engine_auth", "ProviderKind"], ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"],
    ["tests/test_engine_auth.py", "tests/test_providers.py"], ["DIAG-CRED-FLOW"], [EXEC_PG], related=["SEC-009", "ARCH-007"],
    notes="Resolução de conta/credencial testada com fetch injetado; chamada real à API Anthropic/OAuth não roda em CI — PARCIAL.")
rec("INT-005", "Telegram (Bot API)", "Long-poll de comandos + envio de notificações/aprovações. Allowlist de chat.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/channels/telegram.py", "src/roboto/app/loops.py"], ["poll_tick"], ["TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWLIST"],
    ["tests/test_inbound.py"], ["DIAG-DATAFLOW"], [], related=["ARCH-014", "FLOW-014"],
    notes="Constantes exatas de URL da API do Telegram não verificadas em detalhe — PARCIAL.")
rec("INT-006", "Jira / Monday / Trello (issues)", "Três providers de issue SaaS (só IssueProvider; PR fica no forge). Selecionáveis por ROBOTO_ISSUE_PROVIDER; fail-fast se faltar credencial.",
    "CONFIGURABLE", "PARTIAL", ["src/roboto/issues/jira_provider.py", "src/roboto/issues/monday_provider.py", "src/roboto/issues/trello_provider.py"],
    ["JiraIssueProvider", "MondayIssueProvider", "TrelloIssueProvider"], ["JIRA_API_TOKEN", "MONDAY_API_TOKEN", "TRELLO_TOKEN"],
    ["tests/test_jira_provider.py", "tests/test_monday_provider.py", "tests/test_trello_provider.py"], ["DIAG-FORGE-PORTS"],
    [BOARD_PG], related=["ARCH-009"], notes="Existência/seleção CONFIRMADAS; o mapeamento termo-nativo↔canônico de cada adapter não foi inspecionado — PARCIAL.")
rec("INT-007", "Docker host (serviços irmãos de CI)", "Via socket do host, o harness sobe os serviços efêmeros do CI do alvo (postgres/redis) como containers irmãos, para o CI local rodar completo.",
    "IMPLEMENTED", "PARTIAL", ["docker-compose.yml", "src/roboto/app/service_provision.py"],
    ["provision", "teardown"], ["DOCKER_GID"], ["tests/test_service_provision.py"], ["DIAG-CONTAINER"],
    [EXEC_PG], related=["SEC-010"],
    notes="Sobe serviços de CI do alvo via socket do host; comportamento ponta-a-ponta depende do runtime Docker — PARCIAL.")
rec("INT-008", "Postgres", "Núcleo durável (postgres:16). Schema é as migrations; aplicadas idempotentemente no boot. Toda a verdade operacional vive aqui.",
    "IMPLEMENTED", "CONFIRMED", ["docker-compose.yml", "migrations/0001_init.sql", "src/roboto/orchestrator/pg_store.py"],
    ["PostgresStore", "migrate"], ["DATABASE_URL"], ["tests/test_migrate.py", "tests/test_pg_store.py"],
    ["DIAG-ERD-CORE", "DIAG-CONTAINER"], [PERS_PG], related=["ARCH-003", "DATA-001"])

# =========================================================================
# CFG — configuration
# =========================================================================
rec("CFG-001", "Config = banco (fonte única)", "A config operacional vive em `app_config`. O `.env` só semeia no boot (settable_from_env); a tela de setup grava no mesmo lugar; as chaves são re-exportadas para o os.environ (laços leem env vivo).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/config.py", "src/roboto/runtime.py"],
    ["load_config", "settable_from_env", "SETTABLE_KEYS"], [], ["tests/test_config.py"], ["DIAG-CRED-FLOW"],
    [CFG_PG], related=["DATA-005", "ADR-010"])
rec("CFG-002", "Modo setup", "Se falta config obrigatória, o daemon sobe um cockpit de setup (não morre) que persiste as chaves e recarrega. DATABASE_URL/CONSOLE_TOKEN são rejeitados pelo save (bootstrap só por env).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/web/setup.py", "src/roboto/runtime.py", "src/roboto/config.py"],
    ["build_setup_app", "missing_required", "reload_event"], [], ["tests/test_setup.py"], ["DIAG-BOOT"],
    [CFG_PG], related=["CFG-007", "ARCH-001"])
rec("CFG-003", "Seleção de motor", "ROBOTO_ENGINE escolhe o adapter (''|stub|claude_code|codex|aider). claude_code = caminho completo (approval + gerente); codex/aider = full-auto simples.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/config.py", "src/roboto/runtime.py"],
    ["engine", "load_config"], ["ROBOTO_ENGINE"], ["tests/test_config.py", "tests/test_engine.py"], ["DIAG-CONTAINER"],
    [CFG_PG, EXEC_PG], related=["ARCH-004", "SEC-013"])
rec("CFG-004", "Seleção de forge / issue-provider", "ROBOTO_FORGE (github|gitlab) e ROBOTO_ISSUE_PROVIDER (github|native|jira|monday|trello) escolhem os adapters; credencial faltando → fail-fast no boot nomeando a env.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/config.py", "src/roboto/issues/factory.py"],
    ["forge", "issue_provider", "build_forge"], ["ROBOTO_FORGE", "ROBOTO_ISSUE_PROVIDER"],
    ["tests/test_issue_factory.py", "tests/test_config.py"], ["DIAG-FORGE-PORTS"], [CFG_PG], related=["ARCH-009"])
rec("CFG-005", "Troca de modelo por estágio (ao vivo)", "`LiveModels` troca o modelo por estágio (refine/engine/strong/gateway tiers) sem restart, persistindo no app_config; valida que só estágios de motor podem ter prefixo de conta.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/app/live_models.py"],
    ["LiveModels", "Stage", "set_models", "validate"], ["REFINE_MODEL", "ROBOTO_ENGINE_MODEL", "ROBOTO_STRONG_MODEL", "JEV_MODEL"],
    ["tests/test_live_models.py"], ["DIAG-MODEL-ROUTING"], [CFG_PG], related=["ARCH-008"])
rec("CFG-006", "Autonomia / WIP / budget", "ROBOTO_AUTONOMY (careful/normal/free), ROBOTO_WIP_LIMIT (conta só running, 0=ilimitado, ao vivo) e ROBOTO_BUDGET_USD (kill-switch) governam quanto a frota despacha sozinha.",
    "CONFIGURABLE", "CONFIRMED", ["src/roboto/config.py", "src/roboto/orchestrator/pg_store.py"],
    ["claim_next_queued"], ["ROBOTO_AUTONOMY", "ROBOTO_WIP_LIMIT", "ROBOTO_BUDGET_USD"],
    ["tests/test_budget.py", "tests/test_policy.py"], ["DIAG-DRIVER"], [CFG_PG], related=["SEC-012", "FLOW-006"])
rec("CFG-007", "Env de bootstrap", "DATABASE_URL e CONSOLE_TOKEN só vêm por env (nunca no app_config) e são mergeados POR CIMA da config do banco. Faltar DATABASE_URL aborta o boot.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/config.py"], ["BOOTSTRAP_KEYS"], ["DATABASE_URL", "CONSOLE_TOKEN"],
    ["tests/test_config.py"], ["DIAG-BOOT"], [CFG_PG], related=["CFG-001", "SEC-002"])

# =========================================================================
# ADR — architectural decisions
# =========================================================================
rec("ADR-001", "Determinismo primeiro", "Preferir código/processo determinístico à decisão de LLM; a CI é o juiz do 'pronto'. O núcleo orquestrador nunca chama LLM; LLM só dentro dos adapters de motor.",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md", "README.md", "src/roboto/orchestrator/core.py"], [], [], [],
    [], [P("Análise e evolução", "evolution.html")], related=["ARCH-003", "AGENT-013", "AGENT-006"])
rec("ADR-002", "Quem gera não valida", "O revisor é sempre outro agente/modelo que o autor; há guard determinístico (reviewer==author→bloqueador) e guard de modelo (juiz promovido se == escritor).",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md", "src/roboto/agents/review.py", "src/roboto/llm/routing.py"],
    ["review_pr_findings", "build_routing"], [], ["tests/test_review.py", "tests/test_jev_guard.py"],
    [], [], related=["FLOW-003", "AGENT-008"])
rec("ADR-003", "Agente decide com evidência real", "Quem avalia (review, fechamento de épico, refino) recebe do harness a evidência determinística — lê o código engine-scoped, o estado da CI (check_failures) e do conflito (pr_mergeable_state) — e um gate injeta o bloqueador. Não se confia que o modelo cheque sozinho.",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md", "src/roboto/app/pr_cycle.py", "src/roboto/github/app.py"],
    ["ci_blocker_finding", "conflict_blocker_finding", "verify_findings", "check_failures"], [],
    ["tests/test_verify_gate.py", "tests/test_ci_triage.py"], [], related=["FLOW-003", "AGENT-008", "AGENT-010"])
rec("ADR-004", "Gate humano (D7)", "Merge/deploy/mudança de credencial/decisão arquitetural/resolução de conflito/ação destrutiva nunca sem gate humano.",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md"], [], [], [], [], [], related=["SEC-011", "FLOW-005"])
rec("ADR-005", "Agnóstico de plataforma (ports/adapters)", "O núcleo não conhece GitHub; forge e issue-provider são portas com adapters. Trocar de plataforma = trocar o adapter. Invariante: github+github é byte-idêntico ao caminho legado.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/issues/port.py", "src/roboto/issues/factory.py"],
    ["IssueProvider", "PullRequestProvider", "Forge", "CompositeForge"], [], ["tests/test_issue_factory.py"],
    ["DIAG-FORGE-PORTS"], [], related=["ARCH-009", "INT-002", "INT-006"])
rec("ADR-006", "Result<Ok,Error> (não exceção)", "Operações que podem falhar retornam `Result`, não lançam exceção para fluxo de controle. Exceção é só para erro de programação/inesperado.",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md", "src/roboto/result.py"], ["Result", "Ok", "Err"], [],
    ["tests/test_result.py"], [], [], related=["ARCH-003"])
rec("ADR-007", "Estado canônico no daemon, board é projeção", "A verdade do estado da tarefa é o RunState do run mais recente no daemon; o label `status:*` no board é projeção reconciliada a cada tick (self-corrige, re-sincroniza no restart). Preserva blocks humanos.",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/issue_state.py", "src/roboto/github/app.py"],
    ["project_issue_labels_tick", "status_canonico", "set_issue_state_label", "StatusCanonico"], [],
    ["tests/test_issue_state.py"], ["DIAG-RUN-STATE"], [BOARD_PG], related=["ARCH-003", "DATA-006"])
rec("ADR-008", "Right-sizing de modelo", "Escada barato-primeiro: check determinístico → juiz barato (Jev) → frontier tiered. O tier forte é rescue-only por padrão (limiar de arquivos subido 3→6 porque a escada já resgata).",
    "IMPLEMENTED", "CONFIRMED", ["src/roboto/app/tiering.py", "src/roboto/llm/routing.py"],
    ["classificar_tier", "precisa_forte", "_ARQUIVOS_PARA_SER_GRANDE"], ["ROBOTO_TIER_FILES", "ROBOTO_FORTE_UPFRONT"],
    ["tests/test_tiering.py"], ["DIAG-MODEL-ROUTING"], [], related=["ARCH-008", "AGENT-012"])
rec("ADR-009", "Containerizado (D1)", "Python ≥3.11, async por padrão em I/O, containerizado. A imagem é completa por default (WITH_ENGINE=1): motor + CLIs + browsers.",
    "IMPLEMENTED", "CONFIRMED", ["Dockerfile", "docker-compose.yml", "pyproject.toml", "AGENTS.md"],
    ["WITH_ENGINE"], ["WITH_ENGINE"], [], ["DIAG-CONTAINER"], [EXEC_PG], related=["ARCH-001", "SEC-001"])
rec("ADR-010", "Config = DB (single source)", "A config operacional vive no banco; o .env só semeia. Exceção: DATABASE_URL e CONSOLE_TOKEN só por env.",
    "IMPLEMENTED", "CONFIRMED", ["AGENTS.md", "src/roboto/config.py"], ["SETTABLE_KEYS", "BOOTSTRAP_KEYS"], [],
    ["tests/test_config.py"], [], [CFG_PG], related=["CFG-001", "DATA-005"])


def main():
    (ROOT / "data").mkdir(exist_ok=True)
    doc = {
        "meta": {
            "repo": REPO, "commit": COMMIT, "verified_on": VERIFIED,
            "schema": "evidence-map.schema.json",
            "note": "Reverse-engineering evidence map of the roboto/Potter harness. "
                    "Status is implementation maturity; confidence is evidence strength; they are independent.",
        },
        "categories": {
            "ARCH": "Componente arquitetural", "FLOW": "Workflow", "AGENT": "Agente", "TOOL": "Ferramenta",
            "SEC": "Segurança", "DATA": "Dados", "INT": "Integração", "CFG": "Configuração",
            "TEST": "Teste", "ADR": "Decisão arquitetural",
        },
        "records": R,
    }
    out = ROOT / "data" / "evidence-map.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote %s with %d records" % (out, len(R)))


if __name__ == "__main__":
    main()
