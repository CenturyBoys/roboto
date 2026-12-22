# Trilha K — Runtime containerizado (como funciona)

> Documento **operacional** (como o sistema funciona hoje). O *porquê* / a investigação fica em
> [`research/K-runtime-containerizado.md`](https://github.com/CenturyBoys/roboto/blob/main/research/K-runtime-containerizado.md).
> **Princípio-âncora:** sandbox seguro = container **não-root** + egress controlado + timeout por
> task; **1 instância por empresa, N repos via GitHub App** (D17). **Status:** imagem do PoC +
> **preflight** no `main`; hardening de egress/efemeridade como follow-up.

## 1. O que a trilha entrega

O ambiente onde o fleet roda: imagem containerizada reproduzível, não-root, com as ferramentas
pinadas, e uma **validação de pré-condições** antes de trabalhar.

## 2. A imagem (já existente — `poc/Dockerfile`)

| Peça | Como |
|---|---|
| **não-root** | roda como `pwuser` — exigência do Claude Code p/ bypassPermissions (autonomia git/pnpm/PR) |
| **code-intel pinado** | `IDE_CC_VERSION` fixa; o build **falha** se não instalar (pilar de token, F) |
| **Playwright** | imagem base oficial (navegação/login web sob demanda) |
| **Node por-repo** | bootstrap instala em runtime o Node que cada repo pede (`.nvmrc`/engines) — imagem sem opinião |
| **venv dedicado** | evita PEP 668; pip novo sem `--break-system-packages` |
| **fleet skills** | `fleet/skills` → `~/.claude/skills` (trilha C) |

## 3. Preflight — pré-condições antes de trabalhar (novo)

Validação **determinística** no startup do daemon (`app/preflight.check`), a pedido da pesquisa
("validadores de acesso/infra como pré-condição"):

| Check | Falha se |
|---|---|
| `env:OPENROUTER_API_KEY` | faltando (o motor não roteia) |
| `workdir` | o diretório do repo-alvo não existe |
| `disco` | menos que o mínimo livre (default 500MB) |

- **Puro e testável:** recebe os valores lidos (env, caminho, disco livre) e só decide; o I/O
  (`os.environ`, `shutil.disk_usage`) fica no runtime.
- **Não-bloqueante:** loga `✓/✗` por check (a config crítica já é validada em `load_config`) — falha
  cedo e **claro** em vez de o motor flailar no meio da task.

## 4. Isolamento e secrets (decidido)

- **1 instância por empresa, N repos via GitHub App** (D17); observabilidade em Docker (D3).
- Secrets: **ansible-vault** (1 var `ANSIBLE_VAULT_PASSWORD` no GitHub) p/ config estática (D4).

## 4b. Migrations no boot (#276, novo)

O schema era aplicado só pelo **initdb** do Postgres (1º boot do volume) — uma migration nova num banco
**já existente** não se aplicava sozinha (incidente: `config_hash`/`breakdown_draft` faltando → erro
em runtime). Agora o daemon aplica as **pendentes no boot**:

| Peça | O que faz | Onde |
|---|---|---|
| apply_migrations | cria `schema_migrations(filename)`; aplica em ordem os `.sql` não registrados; registra | `orchestrator/migrate` |
| gancho | `PostgresStore.migrate()` roda no `runtime.main` **antes** de subir os laços | `orchestrator/pg_store`, `runtime` |

- **Idempotente:** todas as migrations usam `IF NOT EXISTS` → re-rodar é no-op; um banco criado via
  initdb é só **registrado** (baseline), sem efeito colateral. `pending_migrations` é puro e testado.
- A imagem do app empacota `migrations/` (`Dockerfile`).

## 4c. Aviso de "sem motor" no cockpit (#277, novo)

`ROBOTO_ENGINE=""` (default) = **sem motor** → nenhum laço processa runs, que ficam `queued` pra
sempre **sem feedback**. Agora o `/healthz` expõe `engine` e o cockpit mostra um **banner** quando
vazio ("nenhum motor configurado — runs ficam na fila; defina `stub` ou `claude_code`"). Fecha a
cegueira operacional (`web/console`→`/healthz`, `web/ui/App`).

## 4b. Motor presente por default + nenhum run morre mudo (#362/#363)

A imagem é **COMPLETA por default** (`WITH_ENGINE=1` no `Dockerfile` e no `docker-compose.yml`):
antes o default `0` subia uma imagem **sem o CLI do motor** e o daemon, com `engine=claude_code`
configurado, **reivindicava runs que nunca rodavam** — `start()` devolvia `Ok` cego, `events()`
estourava `ImportError` do `claude_agent_sdk`, e o run ficava `RUNNING` **mudo** (0 eventos) até o
watchdog (15 min). Falha de base. A correção é em camadas (falhar ALTO, nunca mudo):

1. **Imagem completa** (`WITH_ENGINE=1`): o motor sempre está presente. `WITH_ENGINE=0` só pra um
   cockpit deliberadamente sem execução.
2. **Preflight do motor** (`app/preflight.check(engine_cli_ok=...)`): o boot checa o binário do
   motor configurado no PATH; ausente = **falha de preflight** (`✗ motor (claude_code)`), e o
   runtime **NÃO sobe os laços que reivindicam run** (impl/refine/scope/correct/revert/driver) — o
   cockpit sobe pra o operador ver o erro, mas o daemon não finge que trabalha.
3. **`start()` fail-fast** (`engines/claude_code`): CLI ausente → `Err` com motivo, não `Ok` cego.
4. **Invariante do turno** (`app/engine_loop.drive_turn`): **toda** falha (start, FAILED do motor,
   watchdog de inatividade, **qualquer exceção inesperada**) grava o motivo como `session_event`
   ANTES de ir a `FAILED`; e um **heartbeat** ("motor iniciado") marca o começo. Nenhum run some em
   silêncio. Timeout de inatividade segue **folgado** (não corta refine legítimo — ver #363).

## 4f. Contexto da sessão interativa sobrevive a rebuild (volume `engine_conv`)

Conversar na thread com um run **ressuscita a sessão do motor** (`steer_message` → `start_session`),
retomando a **conversa nativa do Claude Code** (`resume=native_session_id`) — o motor volta COM o
contexto já lido, responde direto (não revarre o repo). Mas essa conversa vive em **arquivo no disco**
(`~/.claude/projects/**/*.jsonl` do usuário `roboto`), que **todo rebuild do container apagava** → o id
de resume ficava órfão e caía numa sessão NOVA relendo tudo. O **transcript** (o que a thread mostra)
vive no banco (`session_event`) e já persistia; o que faltava era a **memória viva** da conversa do
motor. Fix: volume nomeado **`engine_conv`** montado em `/home/roboto/.claude/projects` (o Dockerfile
cria o dir **dono roboto** no build p/ o volume herdar o dono, igual `/work`). Agora o contexto
sobrevive a restart/rebuild. (Portabilidade de backup — guardar a conversa no DB — fica como follow-up.)

## 4g. Retenção de dados — poda texto de issue fechada (`ROBOTO_RETENTION_DAYS`)

O `session_event` cresce sem teto (cada mensagem/tool-call vira linha). Política (decisão do dono),
num tick de 6h (`_run_retention`): **issue ABERTA ou evento recente (≤ janela) → mantém TUDO** (thread
vivo, resume); **issue FECHADA/mergeada + evento antigo → zera o `text`** dos eventos (mantém
`kind/tool/at` — o esqueleto da thread: fases + contagem de ações), porque o trabalho já virou
PR/commit (o registro durável). O estado da issue vem do GitHub (`get_issue_state`); só poda `closed`.
Janela por env `ROBOTO_RETENTION_DAYS` (default 30; **0 = desligado**). Determinístico, best-effort —
`app/retention.py` + `store.issues_with_prunable_text`/`prune_event_text`.

## 4d. Reaper de worktree órfão (#368)

Cada run roda num **worktree git isolado** (`/work/.worktrees/{repo}/run-{id}`, branch
`roboto/run-{id}`) — isola árvores de runs concorrentes. O worktree é removido no `finally` do tick;
mas se o processo morre fora dele (rebuild do container, kill, falha antes do try), ele **vaza** — e
como `/work` é **volume persistente**, sobrevive ao restart enquanto o run vira terminal no DB. Os
órfãos acumulam e **prendem a branch**: o ciclo `correct`, ao dar `checkout roboto/run-{id}` no clone
compartilhado, colide (`git: already used by worktree`). Caso real: 7 órfãos (`run-56`…`run-211`).

O **reaper** (`app/workspace.reconcile_worktrees`) recolhe o worktree de todo run **não-ativo**:

| Peça | O que faz | Onde |
|---|---|---|
| `list_run_worktrees` | `git worktree list --porcelain` **∪ varredura de disco** dos dirs `run-<id>` | `app/workspace` |
| `worktrees_to_reap` | DECISÃO pura: worktree de run terminal/ausente (não em `active`) → recolher | `app/workspace` |
| `process_worktree_reaper` | `active` = runs não-terminal no DB; recolhe o resto, por repo | `app/loops` |
| gancho | roda no **boot** (limpa zumbis do rebuild) + **laço periódico** (300s) | `runtime` |

Determinístico e idempotente; `active` = `{queued, running, verifying, waiting}` (o resto —
`done/failed/abandoned` ou ausente — é órfão).

**Dois reforços (caso real run-315/pr-580, #567 arenavalendo).** (1) **Reap na hora pelo watchdog:**
quando o `process_stall_watchdog` mata um run zumbi (processo mudo > timeout), ele **remove o worktree
imediatamente** — não espera os 300s do reaper, senão o `correct` colide no checkout antes. (2) **Modo
B (dir desregistrado):** se o git tira o worktree do registro mas o **diretório sobra** (ex.: branch
deletada no merge), ele fica invisível ao `worktree list` e ainda prende o checkout; agora
`list_run_worktrees` **varre o disco** (acha o órfão → o reaper recolhe) e `remove_run_worktree`
**apaga o diretório na marra** (`rmtree`) quando o `git worktree remove` não dá conta. Follow-up:
dar worktree isolado ao `correct` (hoje usa o clone compartilhado).

## 4e. Reaper de clone principal órfão (#471)

Além dos worktrees por-run, o fleet mantém em `/work/{owner}/{repo}` um **clone principal** por repo
em `config.repos`. Quando um repo é **removido de `config.repos`** (tenant descomissionado, repo
aposentado), o clone não era limpo — acumulava disco para sempre.

O **reaper de clone** (`app/workspace.reconcile_clones`) remove esses clones com um guard
determinístico: **nunca remove enquanto houver run não-terminal no repo**.

| Peça | O que faz | Onde |
|---|---|---|
| `list_orphan_clones` | varre `{root}/owner/repo/` em dois níveis; retorna paths com `.git` fora de `active_repos`; best-effort (erros de disco são logados em WARNING, retorna parcial) | `app/workspace` |
| `orphan_clones_to_remove` | DECISÃO pura: órfão sem run ativo → remover; com run ativo → preservar | `app/workspace` |
| `remove_orphan_clone` | `git worktree prune` → remove `.worktrees/{repo}/` → remove clone; idempotente; erros de remoção logados em WARNING (best-effort em cada passo) | `app/workspace` |
| `reconcile_clones` | orquestra lista → guard → remoção; retorna repos removidos | `app/workspace` |
| `process_clone_reaper` | consulta o Store (`runs não-terminal`), chama `reconcile_clones`, loga `INFO` por repo removido | `app/loops` |
| gancho | roda no **boot** (logo após `process_worktree_reaper`) + **laço periódico** (300s) | `runtime` |

**Guard obrigatório:** `orphan_clones_to_remove` é função pura — `active` = runs em
`{queued, running, verifying, waiting}` bloqueiam a remoção mesmo que o repo não esteja mais em
`config.repos`. Nenhum token/credencial é logado (padrão `_redact` já estabelecido em `workspace`).

## 4f. Auto-merge resiliente — fecha o laço, nunca encalha mudo (#370)

Com `ROBOTO_AUTO_MERGE=1` (inverte o D7 "merge humano" só quando ligado), o fleet mergeia o PR que
aprovou. O jeito antigo era **one-shot inline no review** e **corria com a CI**: disparava o merge
assumindo "CI verde porque o impl chegou ao review", mas o check externo obrigatório (ex.: `verify`,
10min) ainda rodava → `PUT /merge` dava **405**, ele desistia com "mergeie manual", e como o poll só
re-dispara em CI-vermelha/commit-novo, um PR **aprovado+verde+limpo encalhava mudo** (issue travada
em `in-review`, épico parado). Caso real: `arenavalendo/main#515`.

Agora o merge é **idempotente e persistente**:

| Peça | O que faz | Onde |
|---|---|---|
| review marca aprovação | aprovou → grava `approved=True` no `pr_state` (migration `0015`), não mergeia inline | `app/pr_cycle` |
| `should_automerge` | DECISÃO pura: `merge`/`wait` (não-CLEAN)/`escalate` (N falhas)/`skip` | `app/automerge` |
| `process_automerge_tick` | por PR aprovado: confere `mergeable=CLEAN` **de verdade** → mergeia; re-tenta; conta falhas | `app/automerge` |
| laço periódico (90s) | roda o tick quando `ROBOTO_AUTO_MERGE` ligado | `runtime` |

Checa `mergeable_state == "clean"` (não assume CI) → **não corre com a CI**. Após `_MAX_TRIES` (5)
falhas de merge, **ESCALA ALTO** (comenta no PR + loga + zera `approved`) em vez de insistir mudo.
Mesmo princípio das outras trilhas: *o harness fecha o laço no último degrau e nunca falha em
silêncio.*

**Fila de PRs — atualizar a branch (#374):** quando um PR mergeia, o próximo pode ficar `behind`/
`dirty` (saiu da base antiga). Antes isso **encalhava** (o auto-merge só esperava `CLEAN`). Agora
`should_automerge` devolve **`update`** p/ `behind`/`dirty`/`blocked` → o tick chama
`update_pr_branch` (adapter: `PUT /pulls/{n}/update-branch` — merge da base na head). O GitHub
resolve **só-behind** e **conflito trivial** sozinho; a CI re-roda e o tick seguinte mergeia quando
`CLEAN`. **Conflito de CONTEÚDO real** (422) → aciona o Nível 2 (abaixo). Caso real: `#527` mergeou
e deixou `#528` dirty.

**Conflito de conteúdo — o motor resolve, com review (#376, Nível 2):** quando o `update-branch`
recusa por conflito real (mesmas linhas, ou colisão semântica como o nº de ADR do `#530`), o tick
chama `on_conflict` → enfileira um run `agent="conflict"`. O `process_conflict_tick`
(`app/conflict_resolve`) faz checkout da branch, `git merge origin/base`, dá os arquivos em conflito
ao **motor** (prompt `CONFLICT_SYSTEM`) e empurra. **Dois invariantes duros** (merge errado > PR
parado):

1. **Nunca empurra com marcador restante** — `has_conflict_markers` relê do disco; sobrou →
   `merge --abort` + **escala** (comenta no PR + FAILED). Não força-push um `<<<<<<<`.
2. **Resolução de máquina SEMPRE passa por review** — o tick **zera `approved`** no `pr_state` → o
   ciclo normal (review≠autor + CI) valida antes de qualquer merge. Nunca auto-mergeia o que a
   máquina resolveu.

A decisão/guards (`resolve_conflict`, `has_conflict_markers`) são puros e testados; o motor
(`drive_turn`) só edita o conteúdo, atrás do Protocol `ConflictResolver`. Laço só sobe com
`ROBOTO_AUTO_MERGE=1` **e** motor presente. Conservador: só dispara quando o Nível 1 já recusou.

## 5. Follow-ups (backlog)

- **Egress deny-all + allowlist** (GitHub, OpenRouter, feeds) + `--cap-drop=ALL` + `--read-only`.
- **Efêmero 1-por-task + git worktree** dedicado (mecanismo concreto da prevenção de colisão da J);
  estado durável **fora** do container (store externo — trilha M).
- **gVisor/Firecracker** para código **não-confiável** (PR externo no repo público) — não é opcional.
- **Warm-cache** do índice do code-intel (read-only, por-projeto-confiável, assinado) sem furar o
  isolamento efêmero.
- **Injeção runtime de credencial curta** (Vault/OpenBao) para o que é sensível.
