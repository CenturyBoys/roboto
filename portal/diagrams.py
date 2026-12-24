#!/usr/bin/env python3
"""Diagram library — single source for every Mermaid diagram in the portal.

Each diagram is defined ONCE here. Running this module writes the versioned
`.mmd` sources into assets/diagrams/source/ (§5.8). `build.py` imports
`figure_html(id, lang)` to embed the same diagram (with title, the question it
answers, a prose legend, and AEM reference chips) wherever a content fragment
uses the placeholder `{{DIAG:ID}}`. Diagrams follow the repo's own convention
(docs/convencao-diagramas.md): short edge labels, detail goes to the legend,
≤ ~8 nodes, split when it grows.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# id -> dict(title{pt,en}, q{pt,en}, code, legend{pt,en}, refs[list of AEM ids])
DIAGRAMS: dict[str, dict] = {}


def D(id, title_pt, title_en, q_pt, q_en, code, legend_pt="", legend_en="", refs=None):
    DIAGRAMS[id] = {
        "title": {"pt": title_pt, "en": title_en},
        "q": {"pt": q_pt, "en": q_en},
        "code": code.strip("\n"),
        "legend": {"pt": legend_pt, "en": legend_en},
        "refs": refs or [],
    }


# ---------------------------------------------------------------- Architecture
D("DIAG-CONTAINER", "Topologia de containers (C4-Container)", "Container topology (C4-Container)",
  "Quais processos existem, onde rodam e como se comunicam?",
  "Which processes exist, where do they run, and how do they talk?",
  """
flowchart TB
  subgraph host["Host (Docker)"]
    subgraph app["Container app (user: roboto)"]
      daemon["Daemon ASGI\\n(cockpit + webhook + laços)"]
      engine["Motor de coding\\n(Claude Code / Codex / Aider)"]
      ccr["ccr :3456"]
    end
    db[("Postgres 16")]
    vscode["code-server :8089"]
    sock{{"/var/run/docker.sock"}}
  end
  user(["Operador"]) -->|8088 bearer| daemon
  daemon --> db
  engine -->|git/CLI| forge["GitHub / GitLab"]
  engine -->|HTTP| ccr --> or["OpenRouter"]
  daemon -->|webhook| forge
  engine -.->|serviços CI irmãos| sock
  vscode --- app
""",
  "Síncrono = seta cheia; `-.->` = acesso ao socket do host (containers irmãos). O daemon e o motor vivem no MESMO container, como usuário não-root `roboto`. Portas no host: 8088 cockpit, 8089 VS Code.",
  "Solid arrow = synchronous; `-.->` = host-socket access (sibling containers). Daemon and engine live in the SAME container as non-root user `roboto`. Host ports: 8088 cockpit, 8089 VS Code.",
  ["ARCH-001", "ARCH-004", "SEC-010", "INT-008"])

D("DIAG-BOOT", "Sequência de boot do daemon", "Daemon boot sequence",
  "O que acontece do start do processo até os laços rodarem?",
  "What happens from process start to the loops running?",
  """
flowchart LR
  s(["python -m roboto"]) --> db{"DATABASE_URL?"}
  db -->|não| die["aborta"]
  db -->|sim| mig["migra + seed .env"]
  mig --> cfg{"config ok?"}
  cfg -->|não| setup["modo setup\\n(cockpit)"]
  setup -->|salvou| cfg
  cfg -->|sim| loops["exporta env +\\nsobe ~30 laços"]
""",
  "`DATABASE_URL` e `CONSOLE_TOKEN` só vêm por env (bootstrap). Config incompleta NÃO mata o processo — sobe o cockpit de setup e recarrega quando salvo.",
  "`DATABASE_URL` and `CONSOLE_TOKEN` are env-only (bootstrap). Incomplete config does NOT kill the process — it serves the setup cockpit and reloads on save.",
  ["ARCH-001", "CFG-002", "CFG-007"])

D("DIAG-RUN-STATE", "Máquina de estados do run", "Run state machine",
  "Por quais estados uma execução passa e o que a move?",
  "Which states does an execution pass through, and what moves it?",
  """
stateDiagram-v2
  [*] --> queued
  queued --> running: claim
  running --> waiting: gate
  waiting --> queued: retomada
  running --> verifying: PR aprovado
  running --> done: noop/entregue
  verifying --> done: merged
  verifying --> abandoned: PR fechado
  running --> failed: terminal
  running --> queued: retry
  failed --> [*]
  done --> [*]
""",
  "`gate` = readiness/dependência/label não satisfeita. `retomada` = humano responde a interação. `verifying` espera CI/merge; a reconciliação por polling fecha o laço quando não há webhook.",
  "`gate` = readiness/dependency/label not met. `retomada` = human answers an interaction. `verifying` awaits CI/merge; polling reconciliation closes the loop when there is no webhook.",
  ["ARCH-003", "DATA-001", "FLOW-012"])

D("DIAG-ENGINE-SEQ", "Driver de turno do motor (sequência)", "Engine turn driver (sequence)",
  "Como um turno do motor é dirigido e vigiado?",
  "How is one engine turn driven and watched?",
  """
sequenceDiagram
  participant T as drive_turn
  participant E as CodingEngine
  participant S as Store
  T->>E: start(RunSpec)  [start-timeout]
  E-->>T: native_session_id
  T->>S: create_session + RUNNING
  loop guarded_events (idle-timeout)
    E-->>T: MESSAGE / TOOL_CALL
    T->>S: session_event
  end
  E-->>T: FINISHED
  T->>S: record_llm_call + VERIFYING
""",
  "`start-timeout` e `idle-timeout` lêem env em tempo de chamada (configuráveis ao vivo). NEEDS_INPUT/APPROVAL (não mostrado) → cria interação + WAITING; FAILED → grava o motivo + FAILED (invariante de visibilidade).",
  "`start-timeout` and `idle-timeout` read env at call time (live-configurable). NEEDS_INPUT/APPROVAL (not shown) → create interaction + WAITING; FAILED → record the reason + FAILED (visibility invariant).",
  ["ARCH-005", "ARCH-004", "FLOW-013"])

D("DIAG-MODEL-ROUTING", "Roteamento e right-sizing de modelo", "Model routing & right-sizing",
  "Como o harness escolhe o modelo e a conta para cada tarefa?",
  "How does the harness pick the model and account for each task?",
  """
flowchart TB
  task(["Tarefa"]) --> det{"classificador\\ndeterminístico"}
  det -->|forte| strong["tier forte"]
  det -->|base| jev{"Jev promove?"}
  jev -->|sim >=0.6| strong
  jev -->|não| base["tier base"]
  strong --> ref{"id tem prefixo\\nde conta?"}
  base --> ref
  ref -->|sim| acct["conta direta\\n(API / OAuth)"]
  ref -->|não| guard["guard ccr"] --> ccr["ccr → OpenRouter"]
""",
  "Degrau-2: o determinístico decide primeiro; o Jev só PROMOVE (nunca rebaixa). Prefixo `conta,modelo` escolhe a conta; assinatura (OAuth) só serve o motor, nunca o gateway. O guard valida o id no ccr antes de rodar (fallback + motivo).",
  "Two-step: deterministic decides first; Jev only PROMOTES (never demotes). The `account,model` prefix picks the account; subscription (OAuth) serves only the engine, never the gateway. The guard validates the id against the ccr before running (fallback + reason).",
  ["ARCH-008", "ARCH-007", "ARCH-018", "AGENT-012"])

D("DIAG-FORGE-PORTS", "Portas de forge (issue ⊥ PR)", "Forge ports (issue ⊥ PR)",
  "Como issues e PRs são desacoplados da plataforma?",
  "How are issues and PRs decoupled from the platform?",
  """
flowchart TB
  core(["Núcleo"]) --> ip["IssueProvider"]
  core --> pp["PullRequestProvider"]
  ip --> gh1["GitHub"]
  ip --> nat["Nativo (pg)"]
  ip --> saas["Jira / Monday / Trello"]
  pp --> gh2["GitHub"]
  pp --> gl["GitLab"]
""",
  "Duas portas ORTOGONAIS: PR/CI pertence ao forge, não ao backend de issue. `CompositeForge` combina um issue-provider + um forge; invariante: github+github = `GithubForge` byte-idêntico. Credencial faltando → fail-fast no boot.",
  "Two ORTHOGONAL ports: PR/CI belongs to the forge, not the issue backend. `CompositeForge` combines one issue provider + one forge; invariant: github+github = byte-identical `GithubForge`. Missing credential → fail-fast at boot.",
  ["ARCH-009", "ADR-005", "INT-002", "INT-006"])

D("DIAG-ERD-CORE", "Modelo de dados — núcleo (ER)", "Data model — core (ER)",
  "Como run, sessão, efeitos e auditoria se relacionam?",
  "How do run, session, effects and audit relate?",
  """
erDiagram
  run ||--o{ run_event : journals
  run ||--o{ session : has
  run ||--o{ outbox : emits
  run ||--o{ llm_call : audits
  session ||--o{ session_event : feeds
  session ||--o{ interaction : asks
  run ||--o| execution_pr : caches
  outbox ||--o| dead_letter : exhausts
""",
  "`run` é o hub da execução (chave `(tenant, idempotency_key)`). Tudo é escopado por `tenant`. Não existe tabela genérica de 'steps' nem de 'transcript' — transcript é o feed `session_event`.",
  "`run` is the execution hub (key `(tenant, idempotency_key)`). Everything is scoped by `tenant`. There is no generic 'steps' or 'transcript' table — the transcript is the `session_event` feed.",
  ["DATA-001", "DATA-002", "DATA-003", "DATA-004", "SEC-007"])

D("DIAG-ERD-ISSUES", "Modelo de dados — issues nativas (ER)", "Data model — native issues (ER)",
  "Como as issues nativas e seu grafo são persistidos?",
  "How are native issues and their graph persisted?",
  """
erDiagram
  issue ||--o{ issue_label : tagged
  issue ||--o{ issue_assignee : assigned
  issue ||--o{ issue_comment : discussed
  issue ||--o{ issue_edge : depends
  issue_seq ||--|| issue : numbers
""",
  "Postgres é a fonte da verdade; um espelho markdown (`.roboto/issues/NNNN.md`) é write-through best-effort. `issue_edge.kind` ∈ depends_on | child_of | epic. Chave `(tenant, repo, number)`.",
  "Postgres is the source of truth; a markdown mirror (`.roboto/issues/NNNN.md`) is best-effort write-through. `issue_edge.kind` ∈ depends_on | child_of | epic. Key `(tenant, repo, number)`.",
  ["DATA-006", "ARCH-011"])

# ---------------------------------------------------------------- Flows
D("DIAG-REFINE-FLOW", "Fluxo de refinamento (DoR)", "Refinement flow (DoR)",
  "Como uma ideia vira uma issue pronta para codar?",
  "How does an idea become a ready-to-code issue?",
  """
flowchart LR
  idea(["Ideia / issue crua"]) --> eng["motor lê o repo\\n+ pesquisa"]
  eng --> body["reescreve 4 seções"]
  body --> dor{"DoR estrutural?"}
  dor -->|não| eng
  dor -->|sim| judge{"juiz semântico"}
  judge -->|baixa conf| front["FRONTIER"]
  judge -->|ok| ready(["pronta"])
""",
  "DoR estrutural (determinístico): Contexto + Escopo + Critérios de aceite (com `- [ ]`) + DoD. O juiz semântico escala ao FRONTIER quando a confiança é baixa (gerador ≠ validador). Nada coda sem DoR.",
  "Structural DoR (deterministic): Context + Scope + Acceptance criteria (with `- [ ]`) + DoD. The semantic judge escalates to FRONTIER when confidence is low (generator ≠ validator). Nothing codes without DoR.",
  ["FLOW-001", "AGENT-006", "AGENT-007"])

D("DIAG-IMPL-FLOW", "Fluxo de implementação → PR", "Implementation → PR flow",
  "Que passos levam de uma issue pronta a um PR revisado?",
  "Which steps take a ready issue to a reviewed PR?",
  """
flowchart LR
  issue(["Issue pronta"]) --> impl["motor implementa\\n(worktree)"]
  impl --> commit["commit resiliente"]
  commit --> sec{"secret-scan"}
  sec -->|limpo| push["push + PR draft"]
  sec -->|vaza| block["bloqueia"]
  push --> rev{"review ≠ autor"}
  rev -->|reprova| corr["correct"]
  corr --> rev
  rev -->|aprova| ready["PR ready → merge humano"]
""",
  "O PR nasce **draft** e só vira *ready* quando o review aprova (evita merge humano de PR não-aprovado). `correct` re-alimenta o feedback com cap por assinatura de erro. Merge é sempre gate humano.",
  "The PR is born **draft** and only becomes *ready* on review approval (prevents human merge of an unapproved PR). `correct` re-feeds the feedback with an error-signature cap. Merge is always a human gate.",
  ["FLOW-002", "ARCH-006", "SEC-006", "SEC-011"])

D("DIAG-REVIEW-SEQ", "Review com evidência real (sequência)", "Evidence-based review (sequence)",
  "Como o review decide sem ser cego?",
  "How does review decide without being blind?",
  """
sequenceDiagram
  participant H as Harness
  participant R as Revisor (≠autor)
  participant F as Forge
  H->>F: check_failures (CI)
  H->>F: pr_mergeable_state
  H->>H: verify_findings (code-intel)
  H->>R: diff + CI + conflito + convenções
  R-->>H: Findings
  H->>H: gate injeta bloqueador (CI/conflito)
""",
  "O revisor nunca decide cego: o harness entrega o estado real da CI e do conflito e um gate determinístico injeta o bloqueador. Review é lógica/design; lint/tipo/teste/segredo é da CI.",
  "The reviewer never decides blind: the harness supplies the real CI and conflict state and a deterministic gate injects the blocker. Review is logic/design; lint/type/test/secret is CI's job.",
  ["FLOW-003", "AGENT-008", "ADR-003"])

D("DIAG-BREAKDOWN", "Pipeline de breakdown de épico", "Epic breakdown pipeline",
  "Como um épico vira sub-issues com dependências?",
  "How does an epic become sub-issues with dependencies?",
  """
flowchart LR
  epic(["Épico"]) --> gate{"é decomponível?"}
  gate -->|átomo| stop["não quebra"]
  gate -->|épico| llm["LLM: itens + DEPENDE"]
  llm --> pipe["strip → fold DoD →\\nnormaliza deps"]
  pipe --> mat["materializa sub-issues\\n(fan-in DAG)"]
""",
  "O LLM só emite itens/deps; o resto é determinístico (anti-cerimônia, fold de DoD/pesquisa, linear→DAG fan-in). Gate átomo×épico usa `is_single_deliverable`, borderline vai ao Jev.",
  "The LLM only emits items/deps; the rest is deterministic (anti-ceremony, DoD/research folding, linear→fan-in DAG). The atom-vs-epic gate uses `is_single_deliverable`, borderline goes to Jev.",
  ["FLOW-004", "AGENT-005"])

D("DIAG-AUTOMERGE", "Auto-merge resiliente + conflito", "Resilient auto-merge + conflict",
  "Como o merge automático sobrevive a CI/fila/conflito?",
  "How does auto-merge survive CI/queue/conflict?",
  """
flowchart TB
  tick(["tick"]) --> apr{"aprovado?"}
  apr -->|não| skip["ignora"]
  apr -->|sim| st{"mergeable?"}
  st -->|clean| merge["merge"]
  st -->|behind/dirty| upd["update-branch"]
  st -->|dirty+conflito| conf["run conflict\\n(motor resolve)"]
  upd --> wait["aguarda"]
  conf --> rev["volta ao review"]
  tick -->|> 5 tentativas| esc["escala humano"]
""",
  "Só toca PR que a frota aprovou. Conflito nunca é merge cego: um run `conflict` resolve os markers (2 invariantes) e volta ao review. Após 5 tentativas, escala (comentário + Telegram).",
  "Only touches PRs the fleet approved. A conflict is never a blind merge: a `conflict` run resolves markers (2 invariants) and re-enters review. After 5 tries, it escalates (comment + Telegram).",
  ["FLOW-005", "SEC-011"])

D("DIAG-DRIVER", "Driver de avanço de épico", "Epic advance driver",
  "Como a frota avança um épico sozinha, com freios?",
  "How does the fleet advance an epic on its own, with brakes?",
  """
flowchart LR
  tick(["tick 60s"]) --> au{"autonomia\\n+ budget + WIP"}
  au -->|bloqueia| hold["não despacha"]
  au -->|ok| child["por filho aberto"]
  child --> rd{"readiness?"}
  rd -->|não| refine["run refine"]
  rd -->|sim| impl["run impl"]
  child -->|> N falhas| human["needs human"]
""",
  "Freios compostos: autonomia (careful/normal/free), kill-switch de budget, cap de WIP (conta só `running`) e backoff após N falhas. O driver roda DEPOIS do graph-doctor (vê deps já curadas).",
  "Composed brakes: autonomy (careful/normal/free), budget kill-switch, WIP cap (counts only `running`) and backoff after N failures. The driver runs AFTER graph-doctor (sees already-healed deps).",
  ["FLOW-006", "SEC-012", "CFG-006"])

D("DIAG-GRAPH-DOCTOR", "Graph doctor (curas do grafo)", "Graph doctor (graph cures)",
  "Como o grafo de dependências se auto-cura?",
  "How does the dependency graph self-heal?",
  """
flowchart TB
  tick(["tick 90s"]) --> c1["bloqueio obsoleto\\n(deps fechadas) → desbloqueia"]
  tick --> c2["órfão de épico fechado\\n→ re-ancora / needs-human"]
  tick --> c3["failed espúrio\\n→ limpa label"]
  tick --> c4["ciclo de deps\\n→ ESCALA (não apaga)"]
""",
  "Quatro curas determinísticas, best-effort, antes do driver. Nunca apaga arestas de ciclo — escala (`needs-human:cycle`). Re-ancoragem é check-before-create (idempotente).",
  "Four deterministic best-effort cures, before the driver. Never deletes cycle edges — it escalates (`needs-human:cycle`). Re-anchoring is check-before-create (idempotent).",
  ["FLOW-010", "AGENT-013"])

D("DIAG-TRIGGERS", "Gatilhos: webhook + polling", "Triggers: webhook + polling",
  "O que inicia o trabalho — push ou pull?",
  "What starts the work — push or pull?",
  """
flowchart LR
  gh(["Forge"]) -->|webhook HMAC| norm["normaliza evento"]
  norm -->|issue opened| triage["triage"]
  norm -->|PR| review["review"]
  poll(["polling"]) -->|PR novo SHA| correct["correct"]
  poll -->|VERIFYING| rec["reconcile"]
""",
  "Dois caminhos complementares: webhook (push, verificado por HMAC/token) e polling (fallback, debounced). O polling reconcilia runs em VERIFYING quando não há webhook e cobre deadlocks.",
  "Two complementary paths: webhook (push, HMAC/token-verified) and polling (fallback, debounced). Polling reconciles VERIFYING runs when there is no webhook and covers deadlocks.",
  ["FLOW-011", "FLOW-012", "SEC-003"])

D("DIAG-RETRY", "Retry, stall e escalada", "Retry, stall and escalation",
  "O que acontece quando um run falha ou trava?",
  "What happens when a run fails or stalls?",
  """
flowchart TB
  fail(["falha / silêncio"]) --> cls{"classifica"}
  cls -->|stall| r1["requeue 1x"]
  cls -->|transiente| r3["requeue até 3x\\n(backoff)"]
  cls -->|terminal| ded["dead-letter"]
  r3 --> mgr{"gerente?"}
  mgr -->|sim| rescue["resgate one-shot"]
  mgr -->|não| ded
""",
  "Backoff exponencial (30s→1h). `stall` = TimeoutError (1 retry). Zumbi com PR já aberto → DONE, não retry. O gerente (se configurado) tenta um resgate forte one-shot antes do dead-letter.",
  "Exponential backoff (30s→1h). `stall` = TimeoutError (1 retry). A zombie that already opened a PR → DONE, not retry. The manager (if configured) attempts a one-shot strong rescue before dead-letter.",
  ["FLOW-013", "AGENT-011"])

D("DIAG-OUTBOX", "Outbox transacional de efeitos", "Transactional effect outbox",
  "Como efeitos externos são entregues exatamente uma vez?",
  "How are external effects delivered exactly once?",
  """
flowchart LR
  state["muda estado\\n(tx)"] --> ob[("outbox")]
  ob --> pub["publish\\n(cada item)"]
  pub -->|ok| sent["sent"]
  pub -->|falha| defer["defer\\n(backoff)"]
  defer --> pub
  pub -->|> 5| dl[("dead_letter")]
  dl -.->|replay humano| ob
""",
  "O efeito é escrito na MESMA transação do estado (idempotente por `dedup_key`), então nunca há estado sem efeito. Uma falha não trava o lote; após 5 tentativas vai pro dead-letter com replay manual.",
  "The effect is written in the SAME transaction as the state (idempotent by `dedup_key`), so there is never state without effect. One failure does not stall the batch; after 5 tries it dead-letters with manual replay.",
  ["ARCH-016", "DATA-003"])

# ---------------------------------------------------------------- Security / data
D("DIAG-TRUST", "Fronteiras de confiança", "Trust boundaries",
  "Quem confia em quem, e onde estão as fronteiras?",
  "Who trusts whom, and where are the boundaries?",
  """
flowchart TB
  subgraph untrusted["Não confiável"]
    net["Internet / provedores LLM"]
    agentcode["Código gerado por agente"]
  end
  subgraph container["Container (roboto, não-root)"]
    daemon["Daemon"]
    engine["Motor"]
  end
  subgraph hostb["Host"]
    sock{{"docker.sock"}}
  end
  net -->|TLS| engine
  agentcode -->|executa| engine
  engine -.->|controle ~root| sock
  daemon -->|bearer| user(["Operador"])
""",
  "O isolamento forte é do CONTAINER/OS, não do harness. O motor executa código gerado por agente e tem acesso ao socket docker do host (`-.->` = fronteira sensível ≈ root). Ver Limitações.",
  "Strong isolation is the CONTAINER/OS's, not the harness's. The engine runs agent-generated code and has host docker-socket access (`-.->` = sensitive boundary ≈ root). See Limitations.",
  ["SEC-001", "SEC-010", "SEC-013", "SEC-007"])

D("DIAG-CRED-FLOW", "Fluxo de credenciais e segredos", "Credentials & secrets flow",
  "De onde vêm os segredos e como chegam a quem usa?",
  "Where do secrets come from and how do they reach their user?",
  """
flowchart LR
  env([".env"]) -->|semeia no boot| cfg[("app_config\\n(Fernet opt-in)")]
  setup(["setup/console"]) --> cfg
  cfg -->|unseal| os["os.environ"]
  os -->|per-run env| engine["motor"]
  os -->|clone url| git["git (token redigido)"]
  cfg -->|OAuth| seat["seat assinatura"]
""",
  "`.env` só semeia; a verdade é `app_config` (cifra Fernet opt-in via `ROBOTO_SECRET_KEY`). Segredo nunca é mutado no processo pai — vai por `options.env` por-run. Token é redigido em erros de git.",
  "`.env` only seeds; the truth is `app_config` (opt-in Fernet cipher via `ROBOTO_SECRET_KEY`). A secret is never mutated in the parent process — it goes via per-run `options.env`. Tokens are redacted in git errors.",
  ["SEC-004", "SEC-005", "SEC-009", "CFG-001"])

D("DIAG-FS-MAP", "Mapa de acesso ao filesystem", "Filesystem access map",
  "Quem lê e escreve onde no /work?",
  "Who reads and writes where under /work?",
  """
flowchart TB
  clone["/work/owner/repo\\n(clone full)"] --> wt["/work/.worktrees/repo/run-ID\\n(worktree isolado)"]
  engine["motor"] -->|edita| wt
  reaper["reapers"] -->|ceifa órfãos| wt
  cache["/work/.roboto-oauth-cache.json"]
  conv["~/.claude/projects\\n(conversas, volume)"]
""",
  "`/work` é volume persistente. Cada run edita um worktree isolado em `roboto/run-<id>`; reapers removem worktrees/clones órfãos. Conversas do motor vivem num volume próprio (resume sobrevive a rebuild).",
  "`/work` is a persistent volume. Each run edits an isolated worktree on `roboto/run-<id>`; reapers remove orphan worktrees/clones. Engine conversations live in their own volume (resume survives rebuild).",
  ["ARCH-015", "SEC-008"])

D("DIAG-INTERACTION-SEQ", "Interação humana (sequência)", "Human interaction (sequence)",
  "Como um pedido de aprovação para e retoma a sessão?",
  "How does an approval request pause and resume the session?",
  """
sequenceDiagram
  participant E as Motor
  participant H as Harness
  participant U as Humano (Telegram/console)
  E-->>H: NEEDS_APPROVAL
  H->>H: cria interaction + WAITING
  H-->>U: pergunta
  U-->>H: resposta (reply_to)
  H->>E: start(resume_session_id)
""",
  "A retomada é chaveada estritamente por `reply_to_message_id` (Telegram). Aprovação é compartilhada entre console e Telegram: a primeira resposta vence. `respond()` é no-op — retomar = novo `start`.",
  "Resume is keyed strictly by `reply_to_message_id` (Telegram). Approval is shared between console and Telegram: first answer wins. `respond()` is a no-op — resuming = a fresh `start`.",
  ["FLOW-014", "ARCH-014", "DATA-002"])

D("DIAG-DATAFLOW", "Fluxo de dados (DFD nível 1)", "Data flow (level-1 DFD)",
  "Como os dados circulam entre harness, forge e provedores?",
  "How does data flow between harness, forge and providers?",
  """
flowchart LR
  forge(["Forge"]) -->|issue/PR/CI| daemon["Daemon"]
  daemon --> db[("Postgres")]
  daemon -->|prompt| engine["Motor"]
  engine -->|diff/commit| forge
  engine -->|chat| llm(["Provedores LLM"])
  daemon -->|notifica| tg(["Telegram"])
""",
  "O daemon é o ponto central: lê o forge, persiste no Postgres, dirige o motor e notifica. O motor fala com os provedores LLM e devolve diffs/PRs ao forge. Nenhum dado de banco vai ao modelo direto.",
  "The daemon is the hub: reads the forge, persists to Postgres, drives the engine and notifies. The engine talks to LLM providers and returns diffs/PRs to the forge. No database data goes to the model directly.",
  ["INT-001", "INT-003", "INT-005", "ARCH-001"])


def write_sources():
    outdir = ROOT / "assets" / "diagrams" / "source"
    outdir.mkdir(parents=True, exist_ok=True)
    for id, d in DIAGRAMS.items():
        # Mermaid comments require a literal double-percent. Build without %-formatting
        # so "%%" is not collapsed to "%".
        header = "".join([
            "%% " + id + " — " + d["title"]["en"] + "\n",
            "%% Q: " + d["q"]["en"] + "\n",
            "%% AEM: " + ", ".join(d["refs"]) + "\n",
        ])
        (outdir / (id + ".mmd")).write_text(header + d["code"] + "\n", encoding="utf-8")
    return len(DIAGRAMS)


def figure_html(id: str, lang: str) -> str:
    d = DIAGRAMS.get(id)
    if not d:
        return '<div class="mermaid-error">[diagrama %s desconhecido]</div>' % html.escape(id)
    title = d["title"][lang]
    q = d["q"][lang]
    legend = d["legend"][lang]
    refs = "".join('<a class="id-chip" href="evidence-map.html#%s">%s</a> ' % (r, r) for r in d["refs"])
    srclabel = "fonte .mmd" if lang == "pt" else ".mmd source"
    qlabel = "Pergunta" if lang == "pt" else "Question"
    tools = (
        '<button type="button" data-act="zoom-out" aria-label="zoom out">−</button>'
        '<button type="button" data-act="zoom-in" aria-label="zoom in">+</button>'
        '<button type="button" data-act="reset" aria-label="reset">⟳</button>'
        '<button type="button" data-act="fullscreen" aria-label="fullscreen">⛶</button>'
        '<button type="button" data-act="svg" aria-label="download SVG">SVG</button>'
    )
    return (
        '<figure class="figure" data-id="%s">'
        '<div class="fig-head"><p class="fig-title">%s <span class="src-ref">(%s: '
        '<a href="../assets/diagrams/source/%s.mmd">%s.mmd</a>)</span></p>'
        '<span class="fig-q"><strong>%s:</strong> %s</span>'
        '<div class="fig-toolbar">%s</div></div>'
        '<div class="fig-body"><pre class="mermaid">%s</pre></div>'
        '<figcaption class="fig-caption"><span class="legend-inline">%s</span>'
        '<div class="fig-refs">%s</div></figcaption>'
        '</figure>'
    ) % (html.escape(id), html.escape(title), srclabel, id, id, qlabel, html.escape(q),
         tools, html.escape(d["code"]), legend, refs)


if __name__ == "__main__":
    n = write_sources()
    print("wrote %d .mmd sources to assets/diagrams/source/" % n)
    # emit a small catalog json for the diagrams page / validation
    catalog = [{"id": i, "title": d["title"], "q": d["q"], "refs": d["refs"]} for i, d in DIAGRAMS.items()]
    (ROOT / "data" / "diagrams.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote data/diagrams.json (%d entries)" % len(catalog))
