---
status: archived
last_verified: 2026-10-23
archived: 2026-12-23
owner_scope: projeto
note: >-
  Snapshot de PROGRESSO congelado (PRs #1–#114, out/2026). NÃO é referência vigente — o repo seguiu
  muito além (ex.: #493). O estado vivo por trilha está em `docs/status.md`; o "o que falta" vive no
  tracker (issues/milestones). Arquivado na revisão de doc de 2026-12-23 (skill demote-docs, smell #11).
---

# Status — pesquisa → implementação ⚡ (ARQUIVADO)

> ⚠️ **Arquivado em 2026-12-23.** Este é um snapshot de progresso de out/2026 (PRs #1–#114) e NÃO
> reflete o sistema atual. Para o estado vigente, veja [`../../status.md`](../../status.md) e o tracker.

O que do plano (trilhas + decisões D1–D32) **estava no sistema** em out/2026. Legenda:
**✅ feito** · **🟡 parcial** · **❌ não** (desenhado, não construído).

> Fonte: código em `src/roboto` (PRs #1–#114). Última revisão: 2026-10-23.

## Fundação (D1–D11)

| # | Decisão | Status | Onde / nota |
|---|---|---|---|
| D1 | Stack do roboto | ✅ | Python 3.11 async, ports/adapters, `Result` |
| D2 | Escopo/ordem do MVP | ✅ | loop núcleo (refino→issue→impl→PR→review) |
| D3 | Plataforma de observabilidade | 🟡 | console web + `llm_call`; sem SaaS/dashboard externo |
| D4 | Secrets | 🟡 | env/`.env` (modo PAT); sem Vault/OIDC |
| D5 | Checkpoint/continuidade | ✅ | estado no banco + lease/sweeper (versão leve) |
| D6 | Orçamento token/$ | 🟡 | `llm_call` mede; **sem teto/enforcement** por agente |
| D7 | Gate humano | ✅ | merge humano; propor→ok; nada sem aprovação |
| D8 | Orquestrador + persistência | ✅ | máquina de estados no banco, idempotência+lock, sweeper, PgStore |
| D9 | Outbox exactly-once | ✅ | `outbox` + RouterPublisher + dedup_key |
| D10 | Auditoria `llm_call` | ✅ | tabela + `MeteredGateway` (tokens/custo/tier) |
| D11 | Versão prompt/AGENTS por run | ❌ | `llm_call` não grava versão de prompt/guia |

## Loop núcleo + modelos (A/D/F/I + D12–D16)

| Item | Status | Onde / nota |
|---|---|---|
| A — contratos/DoR/DoD/estados | ✅ | `check_issue_readiness`, `RunState` |
| D — review de PR (reviewer≠autor) | ✅ | `agents/review.py` |
| F — token/ferramentas | ✅ | code-intel/ripgrep, regra de busca, medição |
| I — escada/roteamento de modelos | 🟡 | tiers cheap/judge/frontier (OpenRouter/Qwen); refino ainda barato; mapa op→tier não calibrado |
| D12 issue types/sub-issues/Projects | ❌ | usamos issue + label simples |
| D13 GitHub Spec Kit | ❌ | não adotado |
| D14 skills (onde vivem/versão) | ❌ | sem sistema de skills no fleet |
| D15 canal canônico de aprovação | ✅ | Telegram reply "ok" / merge humano |
| D16 mix de modelos por etapa | ✅ | OpenRouter tiers → Qwen via ccr |

## Operação interativa + motores (N / D20–D26, D28–D32)

| # | Decisão | Status | Onde / nota |
|---|---|---|---|
| D20 | Canais + áudio | ✅ | Telegram + STT (`WhisperTranscriber`) |
| D21 | Bot por empresa / tenant do servidor | 🟡 | 1 bot, tenant por config (não control-plane) |
| D22 | Motores via adapters (contrato) | ✅ | `CodingEngine`, `ClaudeCodeEngine`, `StubEngine` |
| D23 | IDs session/execution/interaction | ✅ | model + store; sessão gravada no scope e pr_cycle |
| D24 | `request_human_input` + reply-routing | ✅ | `app/human.py` |
| D25 | Console web + terminal tmux | ✅ | **cockpit PWA** (React/TS, trilha O) + terminal por-run anexado (`COPILOT_MODE=tmux`) |
| D26 | Auditoria de execução (eventos) | ✅ | `session_event` persistido + **SSE** (`/executions/{id}/events`); feed no cockpit |
| D28 | Issue-first + review em todo lugar | ✅ | gate DoR + juiz semântico + escada de review |
| D29 | Opt-in (label/assignee) | ✅ | `github/webhook.py` |
| D30 | Telegram conversa × issue registro | ✅ | propor→ok, editar com ok + comentário de trilha |
| D31 | Engine-scoped (motor monta a issue) | ✅ | `app/scope.py` |
| D32 | Second brain (fatos + FTS) | 🟡 | recall + FTS feitos; **escrita automática + export `.md` faltam** |

## Multi-empresa + temas ainda abertos (D17–D19, D27, trilhas B/C/G/H/J/K/L)

| Item | Status | Onde / nota |
|---|---|---|
| D17 tenancy/Docker image | 🟡 | 1 imagem, 1 tenant/processo, `ROBOTO_REPOS` |
| D18 agente sênior persistente | ❌ | não |
| D19 acesso leitura a dados/APIs da empresa | ❌ | só o repo |
| D27 control-plane multi-empresa (fleet manager) | ❌ | só desenho |
| B — gatilhos ambiente/schedule | ❌ | só reativo (webhook/poll) |
| C — skills (progressive disclosure) | ❌ | não |
| G — memória: write automático + `.md`/git | 🟡 | só recall por ora |
| H — evals/golden set + sandbox forte (gVisor/Firecracker) | ❌ | só gates + `Result` + lease |
| J — merge-queue / test-impact | ❌ | só CI tier-1 |
| K — runtime efêmero | ✅ | Docker/compose; isolamento forte ❌ |
| L — baseline de custo / teto | 🟡 | mede (`llm_call`); sem baseline/teto |

## Trilha O — cockpit de gerência (PWA) — fatias (ver `research/O-interface-de-gerenciamento.md`)

| Fatia | Status | Onde / nota |
|---|---|---|
| 1 — PWA shell + terminal + config no banco/setup | ✅ | `web/ui/` (React/TS/Tailwind), `app_config` (mig. 0006), modo setup |
| 2 — Feed legível ao vivo (SSE) | ✅ | `session_event` (mig. 0007) + `GET /executions/{id}/events` |
| 3 — HITL no front | ✅ | inbox + `POST /interactions/{id}/answer` (mesmo `answer_interaction`); a interação RESPONDIDA vira **balões no feed** (pergunta + resposta, via `interaction_qa_events`) → fica salva no thread-por-issue, não só no card efêmero da execução |
| 4 — Custo agregado + diff | ✅ | `/costs` por execução; `execution_pr` (mig. 0008) + `/diff` |
| 5 — Co-piloto (chat vivo) | ✅ | `SessionHub` + `ClaudeSDKClient`; chat mensageiro; interromper/encerrar imediatos; validado ao vivo |
| 6 — Refino no cockpit + aplicar na issue | ✅ | listar/filtrar issues, refino **engine-scoped** (lê o repo), **📝 aplicar** (corpo limpo → `update_issue`) |
| 7 — Terminal REAL do motor (tmux por-run) | ✅ | `COPILOT_MODE=tmux`: CLI em `roboto-run-<id>`, ttyd `-a` anexa; chat via `send-keys`, feed via transcript |

Pendências da trilha O: aprovação por ação (`can_use_tool` encanado, mas co-piloto usa `bypassPermissions`); comentário-no-diff→agente (gate de review interativo); custo agregado por issue/fleet (L).

**Token de assinatura (auto-refresh, `app/token_sync.py`).** O motor lê o `CLAUDE_CODE_OAUTH_TOKEN` **uma vez, no spawn**. Dois níveis de frescor: (1) o tick de 90s (`_run_token_sync`) escolhe o credential mais fresco (host montado vs. cache do container), renova via `refreshToken` se dentro de 20min do vencimento e faz **hot-reload** da conta; (2) **pré-spawn** (`ensure_token_fresh` em `process_pr_run_tick`, margem `ROBOTO_TOKEN_SPAWN_MARGIN_MS`, default 60min): ao capturar um run de impl, garante TTL cheio **antes** de spawnar — senão um run longo (ex.: ~45min) estoura o token no meio e morre com **401 mid-run** (o tick só serve runs NOVOS). A orquestração é `sync_subscription_token` (I/O injetado, puro-testável); a margem é a alavanca. O link de login (`claude setup-token`) é extraído com os escapes de terminal removidos (CSI + hyperlink OSC 8).

## Resumo
- **Pronto (✅):** o **loop interativo de ponta a ponta** — ideia/issue (incl. motor escaneando o repo)
  → proposta→ok → implementação → PR → review → gate humano; Telegram + **cockpit PWA (trilha O,
  fatias 1–7: chat vivo, refino + aplicar na issue, terminal real do motor em tmux)** + motores +
  auditoria de token + outbox/idempotência/recuperação.
- **Parcial (🟡):** second brain (só lê), observabilidade/secrets/orçamento, tenancy (1 por processo), roteamento fino de modelo.
- **Falta (❌):** control-plane multi-empresa, skills, gatilhos de ambiente, evals/sandbox forte,
  merge-queue/test-impact, versão de prompt por run, Spec Kit, agente sênior/acesso a dados da empresa.
