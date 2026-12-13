# Trilha P · Provedores de Issue — mapa de requisitos e plano

> **Origem:** pedido do dono (2026-12-12) — construir uma **interface para lidar com Issues** que
> contemple a issue vindo de **Monday, Jira e Trello** e, além disso, um **módulo nativo** em que a
> issue **vive no Postgres e espelhada no repo**, como sistema próprio de registro e **alcance** das
> issues.
>
> **Status:** TRILHA COMPLETA (aprovado pelo dono em 2026-12-12). Breakdown no épico **#445** com as
> filhas **#446–#452** (uma por fatia do §9). Branch `feat/P-provedores-de-issue`, PR rascunho **#453**.
> Tudo entregue e verde (`ruff`/`mypy --strict`/`pytest` **1100 passed, 7 skipped**):
> **P0 #446** — modelo canônico + portas `IssueProvider` **e** `PullRequestProvider` (porta ampla,
> §8.7) + `Forge` combinado em `src/roboto/issues/port.py` ✓;
> **P1 #447** — adapters `GithubIssueProvider`/`GithubPrProvider`/`GithubForge` ✓; **re-thread do
> GitHub 100%** — nenhuma camada chama o `GithubAppClient` cru (clusters 1–5 + console + sessão
> interativa) ✓;
> **P2 #448** — `NativeIssueProvider` (Postgres `migrations/0016_native_issues.sql` + espelho
> `.roboto/issues/NNNN.md`, pg=verdade, espelho best-effort) ✓; **espelho versionado em git**
> (`GitIssueMirror`, commit só do path, push off, mensagem limpa) ✓; **ativável no runtime** por
> `ROBOTO_ISSUE_PROVIDER=github|native` (factory + `CompositeForge`: issues nativas, PRs no GitHub —
> §8.7; default `github` = comportamento idêntico) ✓;
> **P3 #449** — cockpit/console cross-provider (`IssueSource`→`Forge`, breakdown, árvore) ✓;
> **P4 #450** `JiraIssueProvider`, **P5 #451** `MondayIssueProvider`, **P6 #452** `TrelloIssueProvider`
> — a partir dos docs oficiais + cliente estrutural mockado + 1 issue de teste cada ✓.
> **UI do cockpit** ✓ — card "Origem das issues" no Monitor (`IssueProviderControl`): github/native
> sempre selecionáveis, Jira/Monday/Trello habilitados **quando têm credencial** (senão "falta
> credencial"); endpoint `/issue-provider` GET/PUT espelha o switcher de motor (persiste no
> `app_config`, vale no restart) e expõe `configured`. Parecer de UX via sub-agente.
> **Clientes httpx reais + ativação SaaS (FEITO ✓):** `JiraHttpClient`/`MondayHttpClient`/
> `TrelloHttpClient` reais; a factory monta o provedor SaaS das credenciais (`IssueProvidersConfig`:
> `JIRA_*`/`MONDAY_API_TOKEN`/`TRELLO_*`), com **falha-rápido** nomeando as env vars quando falta
> credencial; `configured_issue_providers()` diz quais origens são **selecionáveis agora** (github/
> native sempre + cada SaaS com credencial). Cockpit: o endpoint `/issue-provider` devolve
> `configured`; o card habilita/desabilita por credencial (selo "falta credencial" + dica), e a
> troca de um SaaS sem credencial é recusada com `400`. Guia de teste humano em
> **`docs/issue-providers.md`** (env vars por provedor + como testar ao vivo + o que é `workspace`).
> **Hardening (branch `feat/P-hardening-provedores`):** **RNF7** paginação + backoff/rate-limit nos
> clientes SaaS ✓ (já na `main` via #453); **RF3** de→para de status + colunas Monday configuráveis
> por env **e** editor visual no cockpit (`/issue-status-map`, card "Status do board → nosso fluxo") ✓;
> **RNF3** cifra opt-in dos segredos no `app_config` via `ROBOTO_SECRET_KEY` (Fernet, sem chave =
> plaintext como hoje, unseal tolerante a legado) ✓.
> **Follow-ups restantes:** **RNF4** (escrita externa via outbox exactly-once) — NÃO feito: é refactor
> arquitetural cross-cutting, não follow-up; o retry/backoff do RNF7 já cobre a falha transitória na
> prática; tratar como design próprio quando houver necessidade. Rotação de chave/re-seal (RNF3) e
> secret-store externo (Vault/KMS) ficam como evolução.
>
> **Princípio-âncora:** *determinismo primeiro* — o mapeamento entre o modelo de cada provedor e o
> nosso **modelo canônico** é feito por **código**, nunca por decisão de LLM. A issue continua sendo
> **o registro**; o que muda é **onde** o registro pode morar.

---

## 1. Pergunta

Hoje a issue **é** o GitHub (`Issue = fonte de verdade`, D15/D20/D30). O cliente `GithubAppClient`
(`src/roboto/github/app.py`) está chamado **direto** em todas as camadas que leem/escrevem issue —
não há porta de abstração, ao contrário dos **motores de coding**, que já têm o protocolo
`CodingEngine` + adapters (`src/roboto/engines/port.py`, decisão D22).

A pergunta desta trilha: **como desacoplar a issue do GitHub** para que o mesmo fleet — com os mesmos
gates de DoR/DoD, grafo de deps, projeção de status e second brain — opere sobre issues vindas de
**GitHub, Jira, Monday, Trello** ou de um **backend nativo nosso** (Postgres + espelho no repo),
**sem** reescrever a lógica determinística a cada provedor, e **sem** quebrar os invariantes atuais
(idempotência, outbox exactly-once, isolamento por tenant)?

---

## 2. Objetivo e não-objetivos

**Objetivo.** Uma **porta `IssueProvider`** (contrato único) com adapters por provedor + um **modelo
canônico de issue** (id, status, grafo, labels) que toda a lógica agnóstica consome. O cockpit passa
a ser o painel único para **lidar com issues** independentemente de onde elas moram.

**Não-objetivos (nesta trilha).**
- Não trocar o GitHub por outra coisa — GitHub vira **um** provedor entre iguais; continua default.
- Não dar credencial de banco a modelo (D19 segue): qualquer leitura de provedor externo é via
  adapter curado, nunca SQL livre.
- Não implementar nada antes de fechar §8. Esta trilha é o **mapa**, não o código.
- Não suportar *todo* recurso de cada SaaS — só o **subconjunto canônico** que o fleet usa.

---

## 3. Estado atual — o acoplamento com o GitHub (o que precisa mudar)

### 3.1 Domínio da issue hoje (espalhado, sem tipo canônico único)

| Tipo | Arquivo | Papel |
|---|---|---|
| `RawIssue` (`number:int`, `title`, `body`, `labels`, `state`) | `app/issue_graph.py:46` | issue lida do GitHub p/ o grafo |
| `IssueNode` / `IssueEdge` | `app/issue_graph.py:57` | representação no grafo (épico, deps) |
| `IssueDraft` (`title`, `body`) | `agents/refiner.py:33` | issue antes de materializar |
| `IssueRef` (`repo`, `number:int`, `url`) | `github/app.py:21` | issue já criada |
| `Run.issue_id: **TEXT**`, `repo: TEXT` | `migrations/0001_init.sql:9` | **já é string** — bom ancoradouro |

> **Achado-chave:** `run.issue_id` já é `TEXT` (não `int`). O id de issue **já é uma string** no
> núcleo durável — o que falta é torná-la **qualificada por provedor** (ver §4.1).

### 3.2 Toda I/O de issue bate no `GithubAppClient` (sem porta)

**Leitura:** `list_open_issues_full` (`github/app.py:633`), `native_issue_links` (GraphQL,
`:682`), `get_issue` (`:738`), `get_issue_labels` (`:762`), `get_issue_state` (`:536`).
**Escrita:** `create_issue` (`:93`), `update_issue` (`:484`), `set_issue_state` (`:560`),
`set_issue_state_label` (`:880`), `add_label` (`:919`), `remove_label` (`:946`),
`add_assignee` (`:509`).

**Callsites que injetariam a porta** (hoje recebem o client concreto):
`runtime.py` (binding), `app/pr_cycle.py`, `app/breakdown_apply.py:33`, `app/self_heal.py:115`,
`app/graph_doctor.py:38`, `app/effects.py:17` (publishers do outbox), `web/console.py` (UI).

### 3.3 A lógica determinística — já é (quase) agnóstica de provedor

Isto é a boa notícia: a inteligência já está separada da I/O, e **deve continuar** provider-agnostic:

- **Grafo:** `app/issue_graph.py:88 build_graph(issues, native_edges)` — função **pura**, sem I/O.
- **Deps:** `app/deps.py:26 blocked_by(text)` (regex `Depende de #N`), `blocking_labels()`,
  `preserve_links()` (re-injeta marcador se o refino dropar).
- **Épico→filha:** marcador `Parte do épico #N` gravado por `breakdown_apply.py`.
- **Projeção de status:** `app/issue_state.py:24 issue_state_label(agent, state)` → `status:*`
  (determinístico); `IssueLabeler` protocol (`:64`) — **a única porta já existente** (mínima).
- **Self-heal / graph doctor:** `self_heal.py`, `graph_doctor.py` — operam sobre `#N` e labels.
- **Gates de prontidão:** `agents/review.py` (`check_issue_readiness:112`, `check_issue_size:134`,
  `review_issue_semantics:195`) — operam sobre `title`/`body`/critérios, já agnósticos.

**Três premissas embutidas** que cada provedor externo quebra, e que o modelo canônico tem de
absorver: (a) id é **inteiro `#N`**; (b) status é **label `status:*`** do GitHub; (c) deps/épico são
**marcadores no corpo** + **GraphQL nativo** do GitHub.

### 3.4 Second brain (já derivado — só precisa de id canônico)

`memory_fact` (`migrations/0005_memory_fact.sql`): verdade = texto, busca = FTS derivado. Escrito em
`app/reconcile.py:56` com `ref="#N"` ao mergear PR; lido em `app/memory.py:17 recall_block()`. Só
precisa trocar `ref="#N"` por `ref=<id canônico>` (§4.1).

---

## 4. O modelo canônico (o coração da trilha)

Tudo acima consome **um** modelo. Cada adapter traduz o modelo do seu SaaS para/deste canônico — por
código determinístico. Os quatro conceitos canônicos:

### 4.1 Identidade — `IssueId` qualificado por provedor

```
<provider>:<workspace>/<key>
  gh:CenturyBoys/app#442      (GitHub)
  jira:PROJ-123               (Jira)
  monday:1234567890           (Monday item id, board implícito no workspace)
  trello:<cardShortLink>      (Trello)
  native:CenturyBoys/app#87   (nativo — ver §6)
```

- `run.issue_id` (já `TEXT`) passa a guardar o **id canônico**. Retrocompat: um `#N` nu é lido como
  `gh:<repo default>#N`.
- A UI e os logs continuam mostrando o **rótulo curto** do provedor (`#442`, `PROJ-123`), mas a chave
  de junção interna é o id canônico.

### 4.2 Status canônico (enum) × status nativo (tabela de-para por provedor)

Enum canônico (= o que a máquina de estados do fleet entende, hoje embutido nos `status:*`):
`backlog · to-do · in-progress · in-review · blocked · waiting · done · failed`.

Cada adapter mapeia **de→para** o status nativo via **config** (não hard-code): workflow do Jira,
coluna de status do Monday, lista do Trello, label do GitHub. A projeção
`issue_state_label(agent, state)` passa a produzir o **enum canônico**; o adapter o escreve no termo
nativo.

### 4.3 Grafo — arestas canônicas (já existe) + fonte por provedor

`kind ∈ epic-child | depends-on | subissue-native | xref` (`app/issue_graph.py`). O que muda é **de
onde** cada aresta vem por provedor (ver matriz §5). Onde o provedor **não tem** link nativo
(Trello), caímos nos **nossos marcadores** no corpo/descrição — a fonte primária já é nossa (D do
`mapa-issues.md`).

### 4.4 `Issue` canônica (tipo único, substitui `RawIssue`/`IssueRef` fragmentados)

```
Issue:
  id: IssueId            # canônico (§4.1)
  provider: str          # gh | jira | monday | trello | native
  workspace: str         # repo | project | board
  title: str
  body: str              # markdown canônico (adapter converte ADF/HTML↔md)
  state: open|closed
  status: StatusCanonico # §4.2
  labels: list[str]
  assignees: list[str]
  url: str
```

---

## 5. Matriz de capacidades por provedor (o de-para determinístico)

| Conceito canônico | GitHub | Jira | Monday | Trello | Nativo |
|---|---|---|---|---|---|
| Unidade | Issue `#N` | Issue `PROJ-123` | Item (board) | Card | linha `issue` (pg) |
| Corpo | markdown | ADF (converter) | update + colunas | markdown | markdown |
| Status | label `status:*` | workflow status | status column | lista | coluna `status` |
| Épico→filha | sub-issue / `Parte do épico #N` | Epic Link / parent | subitem / connect-board | checklist / card-link | aresta `epic-child` |
| Dep (blocked by) | `Depende de #N` (corpo) | issue link *is blocked by* | dependency column | **sem nativo** → marcador na desc | aresta `depends-on` |
| Labels | labels | labels/components | tags/label column | labels | tabela `issue_label` |
| Assignee | assignees | assignee | people column | members | `assignees[]` |
| Comentário (trilha) | comment | comment | update | comment | `issue_comment` |
| Fechar | state=closed | transition→Done | status Done/archive | archive card | state=closed |
| Fonte do grafo nativo | GraphQL | REST issue-links | API colunas/connect | **fraca/ausente** | própria tabela `edge` |
| Autenticação | GitHub App/token | API token + e-mail (Basic) ou OAuth | API token (header) | key+token (OAuth1) | — (interno) |
| Webhook vs. poll | poll hoje (B) | webhook/poll | webhook/poll | webhook/poll | evento interno |

**Leitura da matriz (dirige o esforço):**
- **Jira** mapeia mais limpo (epic link, issue links, workflow) — mas corpo é **ADF** (precisa
  conversor md↔ADF) e status é **workflow configurável** (de-para por projeto, obrigatório).
- **Monday** é orientado a **board/coluna** — precisa de config de *qual coluna* é status, deps,
  people. Épico via subitem ou connect-boards.
- **Trello** é o mais pobre em estrutura: **não tem dependência nem épico nativos**. Caímos
  inteiramente nos **nossos marcadores** (na descrição do card) + nosso store de arestas. Status = a
  **lista** em que o card está.
- **Nativo** é o mais rico porque é **o nosso modelo** — deps e épico são cidadãos de primeira classe
  (tabela `edge`), sem tradução.

---

## 6. O módulo nativo — issue no Postgres **e** espelhada no repo

O pedido explícito: um módulo onde "a issue fica no Postgres e nos repos", como sistema de **alcance**
(poder consultar/alcançar a issue sem depender de SaaS). Proposta, alinhada ao second-brain
*markdown-first* (Trilha G: verdade = texto, índice = derivado):

- **Postgres = sistema de registro operacional** (consultável: status, grafo, labels, filtros do
  cockpit). Tabelas novas (migration): `issue`, `issue_label`, `issue_edge`, `issue_comment` — todas
  com `tenant` (D17). `number` serial por `(tenant, repo)`.
- **Repo = espelho versionado e auditável.** Cada issue nativa é materializada como markdown em
  `.roboto/issues/NNNN.md` (front-matter: status, labels, deps, épico; corpo = o texto). Commitada no
  repo → a issue "vive no repo", é **alcançável offline**, e tem **história em git** (quem mudou o
  quê). É o mesmo espírito dos ADRs.
- **Qual é a verdade?** Proposta: **Postgres é a verdade operacional** (atômico, transacional, com o
  grafo); o **markdown é o espelho durável** regravado pelo mesmo efeito de outbox (write-through).
  Reconstruível dos dois lados (reindex do md → pg; export do pg → md). *(Decisão a confirmar — §8.3.)*
- **Grafo nativo:** `issue_edge(source, target, kind)` é fonte direta — `build_graph` ganha as
  arestas sem parse de corpo nem GraphQL. O `NativeIssueProvider` é o adapter mais simples de todos.

Benefício: o fleet passa a **funcionar ponta-a-ponta sem nenhuma conta externa** (demo, on-prem,
cliente sem GitHub), e o espelho no repo dá durabilidade/auditoria que o SaaS não garante.

---

## 7. Requisitos

### 7.1 Funcionais

- **RF1** — Porta `IssueProvider` única (contrato §4/§5), com adapters: `github` (refatorar o atual
  por trás da porta, sem mudar comportamento), `jira`, `monday`, `trello`, `native`.
- **RF2** — Todo callsite de issue (§3.2) passa a receber a **porta**, resolvida por `IssueId`/config
  do repo — nenhum `GithubAppClient` direto fora do adapter `github`.
- **RF3** — De-para de **status** (§4.2) configurável por provedor+workspace no cockpit (não
  hard-code); projeção de status escreve no termo nativo.
- **RF4** — Grafo de deps/épico funciona nos 5 provedores: nativo onde há (GitHub/Jira/Monday/Native),
  marcadores no corpo onde não há (Trello) — `build_graph` **inalterado**.
- **RF5** — Gates de DoR/DoD/tamanho/semântica (`agents/review.py`) operam **idênticos** em qualquer
  provedor (já são agnósticos — só não podem assumir `#N`/labels do GitHub).
- **RF6** — Módulo **nativo** (§6): CRUD de issue em Postgres + espelho `.roboto/issues/*.md` no repo,
  via outbox write-through; grafo direto da tabela `edge`.
- **RF7** — Second brain keia por **id canônico** (`ref=<IssueId>`), não `#N` (`reconcile.py`,
  `memory.py`).
- **RF8** — **Cockpit** (a "interface para lidar com issues"): (a) seletor/indicador de provedor;
  (b) telas de **setup de conta** por provedor (tokens, projeto/board, de-para de status) gravando em
  `app_config` (config=banco); (c) abas **Mapa** e **Issues** cross-provider (mesmo grafo, rótulo do
  provedor no nó); (d) **Nova/Rascunho** escolhe o provedor-alvo ao materializar.
- **RF9** — Escrita gated: criar/editar issue externa respeita D30 (editar corpo só com OK humano) e
  D7 (nada destrutivo sem gate). `archive`/`close` segue o mesmo gate.

### 7.2 Não-funcionais

- **RNF1 — Determinismo:** todo de-para é código testável; zero decisão de LLM no mapeamento.
- **RNF2 — Isolamento por tenant (D17):** credenciais e de-para por tenant; um tenant não vê issue de
  outro.
- **RNF3 — Segredos:** tokens dos provedores em `app_config` cifrado / secret-store (segue o padrão
  de `0012_secret_override.sql`), **nunca** no repo.
- **RNF4 — Idempotência & outbox (D8/D9):** escrita em provedor externo passa pelo outbox com
  `dedup_key` (ex.: `create_issue:<tenant>:<rascunho>`); re-tentativa não duplica.
- **RNF5 — Degradação graciosa:** API nativa de grafo indisponível → cai para marcadores/nossas deps
  (padrão já vigente no `mapa-issues.md`), nunca quebra.
- **RNF6 — Economia de token:** o adapter é **código**, não prompt; nenhuma chamada de modelo entra no
  caminho de I/O de issue.
- **RNF7 — Rate limit:** cada adapter respeita o limite do seu SaaS (backoff); poll respeita cursor
  (`0004_channel_cursor.sql` como precedente).

---

## 8. Decisões a fechar (para o dono verificar antes de codar)

> Seguindo o padrão de `DECISOES-A-FECHAR.md` — proposta + ponto de vista. Receberão número `D-nn` na
> aprovação.

- **§8.1 — Escopo de provedores da 1ª entrega.** Proposta: **GitHub (refactor) + Nativo** primeiro
  (provam a porta sem custo de SaaS externo); Jira/Monday/Trello em fatias seguintes. *Confirmar se o
  dono quer um externo já na 1ª (e qual).*
- **§8.2 — Grão do mapeamento 1:1 vs. mesclado.** Um repo/tenant fala com **um** provedor por vez, ou
  o mesmo backlog pode **misturar** provedores (ex.: épico no Jira, filha no GitHub)? Proposta:
  **um provedor por repo/workspace** na 1ª entrega (grafo cross-provider é complexo); id canônico já
  deixa a porta aberta para misturar depois.
- **§8.3 — Verdade do módulo nativo.** Postgres-verdade + md-espelho (proposta §6) **ou** md-verdade +
  pg-índice (mais aderente ao Trilha G)? Impacta o fluxo de escrita.
- **§8.4 — Poll vs. webhook por provedor.** Manter **poll** (como hoje, Trilha B) para todos, ou
  adotar **webhook** onde o SaaS oferece (Jira/Monday/Trello)? Proposta: poll primeiro (menos
  superfície), webhook como otimização.
- **§8.5 — Conversão de corpo.** Jira (ADF) e Monday (updates/colunas) não são markdown puro. Proposta:
  markdown canônico + conversor por adapter; aceitar *lossy* controlado (logar o que não converte).
- **§8.6 — Identidade/inteiro `#N`.** Confirmar que podemos abandonar a premissa "issue é inteiro" no
  núcleo (parse de `#N` vira detalhe do adapter GitHub/Native). Já viável porque `run.issue_id` é
  `TEXT`.

### §8.7 — Porta de PR/CI separada do IssueProvider (DECIDIDO 2026-12-12)

O re-thread do P1 revelou que vários callsites (sobretudo `app/pr_cycle.py`) misturam operações de
**issue** e de **PR/CI** no mesmo `GithubAppClient`. Decisão do dono: **abstrair também PR/CI** (porta
ampla), mas como um **port SEPARADO** — `PullRequestProvider` (abrir/ler/revisar/mergear PR, CI) —
**ortogonal** ao `IssueProvider`. Racional: PR/CI pertencem ao **code forge** (GitHub/GitLab),
enquanto a issue pode viver no Jira/Monday/Trello. Jira/Monday/Trello implementam **só**
`IssueProvider`; o code forge continua GitHub. O adapter GitHub implementa **os dois** ports. Assim
dá para ter, ex.: forge GitHub + issues no Jira. Identidade do PR = `PrId` (análogo ao `IssueId`).

---

## 9. Plano de entrega (fatias incrementais — determinismo e porta primeiro)

Cada fatia é entregável e verificável por CI (tier-1: ruff/mypy/pytest + front typecheck/vitest).

- **Fatia 0 — Modelo canônico + porta (sem mudar comportamento).** Criar `Issue`, `IssueId`,
  `StatusCanonico`, e o protocolo `IssueProvider` em `src/roboto/issues/port.py` (espelhando
  `engines/port.py`). `build_graph`/`deps`/`review` passam a falar canônico. **Nenhum** provedor novo
  ainda. *Verificação:* testes atuais passam intactos.
- **Fatia 1 — `GithubIssueProvider` por trás da porta.** Mover `GithubAppClient` (I/O de issue) para
  trás do adapter `github`; re-threadar os callsites (§3.2) para receber a porta. Comportamento
  idêntico. *Verificação:* suíte atual verde, zero diff funcional.
- **Fatia 2 — `NativeIssueProvider` (Postgres + espelho no repo).** Migration (`issue`,
  `issue_label`, `issue_edge`, `issue_comment`), adapter, outbox write-through p/ `.roboto/issues/*.md`.
  Fleet roda ponta-a-ponta **sem conta externa**. *Verificação:* ciclo refino→issue→grafo→status
  sobre o nativo; reindex md↔pg idempotente.
- **Fatia 3 — Cockpit cross-provider (RF8).** Seletor de provedor, abas Mapa/Issues lendo canônico,
  tela de setup de conta (`app_config`), de-para de status editável. *Verificação:* design-review
  (sub-agente de UX, conforme `[[ux-design-via-subagente]]`) + vitest.
- **Fatia 4 — `JiraIssueProvider`.** Auth, de-para de workflow, epic link/issue links, conversor
  md↔ADF. *Verificação:* conta sandbox; grafo e status round-trip.
- **Fatia 5 — `MondayIssueProvider`.** Mapa de colunas (status/deps/people), subitems/connect-boards.
- **Fatia 6 — `TrelloIssueProvider`.** Lista↔status, marcadores na descrição p/ deps/épico (sem
  nativo), labels.

> A ordem segue §8.1: **porta + nativo** provam o desenho barato; cada SaaS entra atrás da porta já
> estável. Second brain por id canônico (RF7) entra junto da Fatia 0/1.

### §9.1 — Mapa de CLUSTERS do re-thread (P1 parte 2)

O uso do GitHub no código se resolve em **clusters coesos** (não sites isolados): converter um
protocolo compartilhado arrasta seus consumidores. Cada cluster = 1 lote verde+commit.

- **Cluster 1 — projeção/manutenção do grafo (FEITO ✓):** projeção de status, RF7 (second brain),
  `retention`, `graph_doctor`, `epic_closing`, `epic_review` (loops), `reconcile`.
- **Cluster 2 — console/UI (= P3 #449) (FEITO ✓, `33a1df4`):** `web/console.py` (`IssueSource`→`Forge`)
  + `breakdown_apply` (`GithubIssueOps`→`IssueProvider`) + `issue_tree_cache`/`compute_tree_payload`
  (`TreeIssueSource`→`IssueProvider`). `build_app(issue_source: Forge)`.
- **Cluster 3 — ciclo de PR (FEITO ✓, `0de41c3`):** `pr_cycle.py` (`GithubPrOps`→`Forge`) + `revert` +
  `correct` + `conflict_resolve` + `automerge`/`pr_poll` (→`PullRequestProvider`). Port ganhou
  `add_assignee`, `list_open_prs`, `checks_failed`.
- **Cluster 4 — inbound/refino/poll (FEITO ✓, `9608be0`):** `inbound.py` (`IssueLister`→`IssueProvider`)
  + `loops.process_refine_tick` + `poll_tick` + `comment_poll` (`CommentLister`→`IssueProvider`). Port
  ganhou `list_open_issues` (nº+título) e `list_recent_comments`. `scope` não tocava issue → intacto.
- **Cluster 5 — driver de épico (FEITO ✓):** `loops.process_driver_tick` (`_EpicSource` canônico);
  `epic_driver.drive_epic` fica PURO/inalterado (o tick converte `Issue`→tupla internamente).
- **Resíduo (FEITO ✓, `1203df1`):** sessão interativa (`runtime.py`) lê a issue pela porta.

Re-thread do GitHub **100% concluído**: o `GithubAppClient` só é tocado pelos adapters
`GithubIssueProvider`/`GithubPrProvider`/`GithubForge`; nenhuma camada de app/web o chama cru.

---

## 10. Riscos

- **R1 — Re-threading amplo (Fatia 1):** muitos callsites tocam o client direto. Mitigar com
  `blast_radius` antes e injeção por construtor; a porta `IssueLabeler` já existente mostra que dá.
- **R2 — De-para de status frágil:** workflow do Jira/coluna do Monday variam por projeto. Mitigar:
  de-para **em config** (banco), validado no setup, com fallback explícito e log.
- **R3 — Grafo cross-provider:** misturar provedores num grafo é complexo → §8.2 adia para depois.
- **R4 — Perda na conversão de corpo (Jira ADF/Monday):** §8.5; aceitar lossy logado, nunca silencioso.
- **R5 — Segredos de múltiplos SaaS:** superfície de credencial cresce → RNF3, secret-store + tenant.

---

## 11. Verificação / testes

- **Função pura primeiro:** cada de-para (status, grafo, id) é testado como função pura (como
  `tests/test_issue_graph.py` já faz para o grafo).
- **Contrato da porta:** uma suíte de conformidade roda **os mesmos** cenários contra cada adapter
  (fake/sandbox) — garante que o fleet não vê diferença entre provedores.
- **Ponta-a-ponta no nativo:** ciclo completo refino→gate→issue→grafo→status→second brain sem SaaS.
- **UI:** design-review + vitest nas abas Mapa/Issues/Setup.

---

## 12. Relações

- Depende de / estende: `mapa-issues.md` (grafo atual), Trilha G (`G-memoria-e-second-brain.md`,
  second brain), D22 (`EngineAdapter` — precedente de porta+adapter), D15/D20/D30 (issue=registro),
  D17 (tenant), D19 (sem SQL livre a modelo), D7 (gate humano).
- Alimenta: Trilha O (cockpit) — a aba de issues passa a ser cross-provider.
