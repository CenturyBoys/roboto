# Breakdown de épico (refino destrincha épico em sub-issues)

> **Em construção** — feature #203. O refino/definição de issue é o **coração do fleet**; esta
> trilha o ensina a reconhecer um **épico** e destrinchá-lo **ponto a ponto** em sub-issues
> **esqueleto**, conversando com o humano nas dúvidas e encadeando por dependência.

## Visão

Hoje o refino é **1→1** (um pedido → uma issue). Um épico é largo demais para uma issue só. A ideia:

1. **Detectar** que a issue é um épico (heurística determinística — não decisão cega de LLM).
2. Entrar em **modo breakdown**: propor **N sub-issues leves** (título + pontos a cobrir), a decisão
   do destrinchar **conversada** com o humano.
3. **Pesquisar na web** quando o texto não basta (validar lib/versão, abordagem) e citar a fonte.
4. Perguntar (`PERGUNTA:`) o que não dá pra inferir de texto/pesquisa.
5. Com **OK humano**, materializar as sub-issues no GitHub **encadeadas** (`Depende de #N`), linkadas
   ao épico. Cada uma é **refinada a fundo 1-a-1** depois, quando for a vez.

O encadeamento pluga direto no **gate de dependência** ([`app/deps.py`](../trilha-j-escala.md)):
a sub-issue `Depende de #N` fica em `WAITING` até a anterior fechar. E o **DoR gate** garante que um
esqueleto não é implementado antes de ser refinado — a própria falta de DoR puxa a conversa 1-a-1.

```mermaid
flowchart TB
  R[refino conversa] --> D{é épico?}
  D -->|não| One([1 issue, fluxo normal])
  D -->|sim| B[modo breakdown: N esqueletos]
  B --> Q{dúvida?}
  Q -->|sim| P[PERGUNTA / pesquisa web] --> B
  Q -->|não| OK{OK humano?}
  OK -->|sim| M[cria N sub-issues encadeadas - Depende de #N]
  M --> L[gate segura em ordem · DoR puxa refino 1-a-1]
```

## O que já existe (incrementos 1–2)

**Incremento 1 — base determinística** em [`agents/breakdown.py`](https://github.com/CenturyBoys/roboto/blob/main/src/roboto/agents/breakdown.py):

- **`is_epic(title, body)`** — heurística: "épico"/"epic" como palavra no título é sinal forte;
  senão soma sinais do corpo (palavra épico, ≥8 checkboxes, ≥3 cenários/critérios, menção a
  breakdown) e decide por ≥2 sinais. "epicentro" **não** dispara (casamento por palavra).
- **`parse_breakdown(text)`** — lê o formato que o motor emite (`ITEM:` + pontos `- `). Resolve a
  dependência de cada item: `DEPENDE: nenhuma` (independente), `DEPENDE: #N` (dependência **NOMEADA**
  de um item anterior → forma um **DAG raso**, não uma fila) ou ausente/`da anterior` (encadeia no
  anterior). Índice nomeado inválido cai no default conservador.
- **`skeleton_body(item, dep_number)`** — monta o corpo do esqueleto; `dep_number` é o número real já
  resolvido (encadeamento simples **ou** DAG), e a frase `Depende de #N` é a mesma que o gate
  `blocked_by` reconhece. Além do bloco `🔎 Pesquisa`, **auto-injeta blocos por DIMENSÃO** da
  sub-issue (🎭 Jornada & UI, 🗄️ Migração, 🔒 Garantias transversais) — a cobertura vira estrutural.

**Incremento 2 — modo breakdown conversacional** em `agents/refiner.py`:

- **`breakdown_converse(transcript, gateway)`** — passo multi-turno (espelha o `converse()` do
  refino normal): devolve uma **pergunta** (`PERGUNTA:`) quando falta info, ou o **breakdown**
  (lista de esqueletos já encadeados) quando dá pra propor.
- **`BREAKDOWN_SYSTEM`** — o contrato do prompt: dependência **nomeada** (`DEPENDE: #N`, grafo e não
  fila), **um item = uma responsabilidade** (não funde concerns; bug nomeado vira item próprio),
  épico arquitetural começa por **pesquisa + ADR** (com garantias transversais e testes de
  durabilidade), épico com **usuário final** exige ≥1 item de **UI/jornada**, e doc "antes de
  implementar" **não** é o último item. Também **instrui a pesquisar na web** citando a fonte.

**Incremento 3 — materializar no GitHub** em `app/breakdown_apply.py`:

- **`materialize_breakdown(github, repo, epic_number, breakdown)`** — cria as sub-issues **em ordem**,
  cada uma com `Depende de #<número real da anterior>` (números que só existem após criar → criação
  sequencial) + `Parte do épico #N`. Comenta no épico o **índice** das filhas (guarda-chuva).
- **Encadeamento real:** a dependência aponta pro número GitHub de fato, então o gate `blocked_by`
  já segura cada filha em WAITING até a anterior fechar. `DEPENDE: nenhuma` no meio não encadeia.
- **Fail-fast:** para na 1ª falha de criação (não deixa cadeia pela metade silenciosa); as já criadas
  permanecem e aparecem no comentário do épico.

**Quem é filha do épico (duas fontes, UM conjunto).** O `Parte do épico #N` no corpo e o **índice**
comentado no épico (`- [ ] #N — título`) devem apontar o MESMO conjunto. O **driver** (`epic_driver`)
e o **review de fechamento** (`epic_closing`) agora leem AMBAS as fontes: filha = marcador no corpo
**OU** presença no índice. Antes o driver só olhava o marcador — uma filha que o perdeu (ou nunca
ganhou, só entrou no índice) ficava **órfã do driver** (nunca implementada), mas o epic-closing a
contava pelo índice e **segurava o épico aberto pra sempre** (caso real: `arenavalendo/main#526`,
folha do épico #80). E "filha é ela mesma um épico?" (→ subdividir, não codar) é sinal **estrutural**
(label `epic` ou "épico"/"epic" no TÍTULO), não a heurística de corpo — senão uma folha com prosa +
muitos checkboxes vira "épico" e some do despacho.

**O refino PRESERVA o vínculo.** O marcador `Parte do épico #N` (e `Depende de #N`) vive no corpo, e o
refino **reescreve o corpo inteiro** — podia soltar o marcador e a filha **desligava do épico** (bug
real: `#567/#568` detacharam do `#77` após refinadas → caíam em "Avulsas" na Frota, e o épico ficava
"sem filhas abertas"). Guard determinístico no boundary de escrita (`app/deps.preserve_links`): antes
do `update_issue` do auto-apply do DoR, reinjeta os `Parte do épico #N`/`Depende de #N` do corpo
ORIGINAL que sumiram no refinado (idempotente — não duplica, não inventa). Determinismo primeiro: não
se confia no modelo lembrar de repetir o marcador.

> **Follow-up de fechamento conta como filha.** Quando as filhas do índice fecham e o review de
> fechamento acha lacunas, o `epic_closing` abre uma issue de **follow-up** com `Parte do épico #N` no
> corpo — mas ela NÃO entra no índice comentado. Como o guard de "filha aberta" agora lê as **duas
> fontes**, esse follow-up ABERTO segura o re-tick: sem isso o guard só via o índice (todo fechado) e
> criava um follow-up NOVO a cada tick de 5 min (spam real: `arenavalendo/main#538/#539/#540`).
>
> O título do follow-up **não** carrega a palavra "épico"/"epic" (é `Follow-up de fechamento do #N`),
> senão o `is_epic` dispararia pelo título (o sinal de título curto-circuita o guard `Parte do épico
> #N`) e o follow-up viraria "épico" → seria **destrinchado em micro-issues** ao dirigir o pai (cascata
> real: `#540` → `#541`-`#554`).

**Incremento 4 — cockpit (endpoints + painel)**:

- **`POST /issues/{n}/breakdown`** (propor) — checa `is_epic`, roda `breakdown_converse` semeado com
  título+corpo do épico, devolve `{question}` **ou** `{items}` — **sem criar nada** (409 se não parece
  épico).
- **`POST /issues/{n}/breakdown/apply`** (materializar) — recebe os itens **confirmados/editados pelo
  humano** e chama `materialize_breakdown`. Só cria o que o painel enviou (OK humano no código).
- **Painel `BreakdownPanel`** no refino: botão *Destrinchar épico* → lista editável (título, pontos,
  "depende da anterior") → *Criar N sub-issue(s)*; mostra os links das filhas criadas. O *Destrinchar*
  nunca cria; a criação é um segundo clique explícito.

**Incremento 5 — rascunho durável** (sobrevive a F5 e troca de dispositivo):

- Tabela `breakdown_draft` (migration 0011), chave `(tenant, repo, issue)`, 1 linha por épico (upsert);
  métodos no `Store` (InMemory + Postgres).
- **`GET/PUT/DELETE /issues/{n}/breakdown/draft`** — ler / salvar / descartar. O `apply` **apaga** o
  rascunho ao materializar (não reabre uma proposta já criada).
- UI: o `BreakdownPanel` **restaura** o rascunho ao abrir, faz **autosave** a cada edição, e tem
  **descartar rascunho**. Agora dá pra propor, sair, dar F5 (ou trocar de máquina) e voltar pra
  finalizar — a proposta editada continua lá.

**Incremento 6 — dimensões de cobertura + DAG + gate determinístico** (refino do próprio processo):

Revisão de um destrinchamento real (épico #73 do arenavalendo, em 3 lentes: arquitetura de software,
de sistema e UX) mostrou que os defeitos eram **do processo**, não do épico: cadeia 100% serial,
dimensões (UX, idempotência, testes duráveis) virando "bala solta" dentro de features, e itens
inchados. As correções tornam a cobertura **estrutural**, não dependente do motor lembrar:

- **Dependência NOMEADA (DAG):** `SubIssueSkeleton.depends_on_index` + `DEPENDE: #N` no parser e
  resolução no `materialize_breakdown` — pendura cada item no antecessor REAL (não na fila), sem
  serializar trabalho paralelizável nem empurrar transversais pro fim.
- **Detectores de dimensão** em `breakdown.py`: `is_architectural()` (ADR/durável/idempotência/
  scheduler/"se sobrepõe a #") e `needs_ux()` (usuário final: tela/notificação/jornada/PWA).
- **Gate de cobertura `review_breakdown(title, body, breakdown)`** — determinístico, **não bloqueia**:
  avisa o humano o que o destrinchamento provavelmente deixou passar (épico arquitetural sem
  pesquisa/ADR, épico com usuário sem UI/jornada, doc de fluxo como último item, sub-issue inchada).
- **Seeding por dimensão** no `skeleton_body`: itens de UI/schema/durável ganham checklists prontos
  (jornada/notificações, migração/backfill, idempotência/ownership/testes de crash-restart).
- **Cockpit:** `POST /issues/{n}/breakdown` devolve `warnings`; o `BreakdownPanel` os mostra num
  painel âmbar **antes** de criar — o operador revisa a cobertura e decide.

**Incremento 7 — right-sizing respeita o TIPO da task + unifica épico↔destrinchar:**

O gate de "é épico" media só pela **contagem de critérios de aceite** (`check_issue_size`, teto 7),
confundindo *minucioso* com *grande*: uma task de **um entregável** (spike/definição) pode ter 10
critérios sem ser multi-PR. Caso real: a #294 ("Pesquisar idempotência…", um spike cujo done é 1
doc) foi barrada no implement como "épico". Pior, o `is_epic` (gate do Destrinchar) usava sinais
diferentes → o operador ouvia *"quebre"* mas **o botão não aparecia**. Correções:

- **`task_class.is_single_deliverable()`** — spike/definição (confiança alta) = entregável único;
  nunca é épico por contagem de critérios.
- **`check_issue_size(draft, *, single_deliverable=False)`** — isenta o entregável único; o chamador
  classifica o tipo e passa (console `implement`/`breakdown`, `loops` do refino).
- **Unificação:** o gate do `breakdown-propose` passa a ser `is_epic(...) OR oversized` — então toda
  issue barrada como épico-por-tamanho é **destrinchável** (fim do "quebre, mas sem botão").

**Incremento 8 — bom julgamento: átomo × épico, anti-cerimônia, fan-in, veredito (épico #360):**

Um destrinchamento real ruim (o `arenavalendo/main#486`, spike de discovery de **artefato único**)
expôs três armadilhas **do processo**: estilhaçar um spike que entrega um só comentário em 9
sub-issues, numa **cadeia linear** espúria, incluindo **issues-cerimônia** ("consolidar", "converter
perguntas em issues", "fechar a issue"). O motor nunca perguntava *se* devia quebrar. Correções
(determinismo primeiro; o LLM propõe, o harness verifica, o Jev classifica no limite, e o veredito
**concatena** os sinais):

- **Gate de decomponibilidade `is_decomposable(title, body, *, decider)`** (#355): antes de propor,
  decide **átomo × épico**. `is_single_deliverable` (determinístico) barra o spike/definição de
  confiança alta — foi o que faltava no #486; no limite escala pro **Jev** via `assess_epic`.
  Hard-block só no sinal **forte** (nunca retira o permitir `is_epic/oversized` já existente). O
  `propose` devolve `{atom: true, reason}` e **não chama o motor**.
- **Filtro de cerimônia `strip_ceremony(breakdown)`** (#356): passo de **DoD do épico**
  (consolidar/revisar o registro, converter perguntas em issues, fechar/encerrar) **não vira issue**
  — é removido e re-mapeia as dependências dos sobreviventes. Pertence ao DoD do épico.
- **Fan-in `normalize_dependencies(breakdown)`** (#357): cadeia linear **espúria** de frentes de
  pesquisa/discovery (paralelizáveis) é reclassificada como **fan-in** — as frentes ficam
  independentes e o agregador depende de **todas** (`depends_on_indices`, materializado como
  `Depende de #a, #b`). Sequência real de implementação fica intacta (conservador).
- **Prompt `BREAKDOWN_SYSTEM`** (#358): exemplo concreto de `DEPENDE: #a, #b, #c` (fan-in nomeado) +
  regras "não estilhace entregável único" e "passo de DoD não é item".
- **Veredito `breakdown_verdict(...)` + gate pré-apply** (#359): parecer estruturado
  (`ok | warn | block`) que **concatena** os sinais (átomo, cerimônia, fan-in, cobertura + fonte
  Jev). O `apply` **recusa com 422** quando bloqueia (átomo, ou só sobrou cerimônia) e devolve o
  parecer pro cockpit.

Pipeline no `propose`: `parse → normalize_dependencies (fan-in) → strip_ceremony → review → verdict`.

**Incremento 9 — anti micro-decomposição: dobrar "Pesquisar X" na "Implementar X" (#372):**

Dogfood do épico `arenavalendo/main#80` (ciclo de vida do PWA) expôs que o breakdown gerava um par
**"Pesquisar X" + "Implementar X" por FACETA** (4 pares + doc + teste = 10 issues). As pesquisas eram
spikes legítimos, mas **micro demais**: cada "Pesquisar X" virava issue própria com ciclo inteiro
(refino→impl→review→merge) só p/ entregar um doc. A pesquisa por-faceta é a **fase 🔎 da própria
impl**, não uma issue. O gate do inc. 8 não pegava (a cadeia impl→pesquisa é *real*, então o fan-in
não dispara). Correção (régua do dono: dobrar na impl, sem issue de pesquisa):

- **`fold_research_pairs(breakdown)`** (determinístico): "Pesquisar X" com "Implementar X" de mesmo
  assunto → **remove o item de pesquisa**, injeta seus pontos na impl (viram o bloco 🔎 via
  `skeleton_body`) e re-mapeia as deps (a impl deixa de depender do item sumido). Conservador: só
  dobra quando HÁ uma impl do mesmo assunto; discovery/ADR transversal avulso fica.
- **Prompt `BREAKDOWN_SYSTEM`**: "não crie 'Pesquisar X' separado quando há 'Implementar X' — a
  pesquisa é o 🔎 do item; só 1 discovery/ADR transversal por épico, nunca por faceta."
- **Pipeline do propose:** `strip_ceremony → fold_research_pairs → normalize_dependencies → review`.

No shape do #80: **10 → 6** (as 4 pesquisas dobram nas 4 impls; sobram impl-por-faceta + ADR + teste).

## Próximo

10. Dogfood: destrinchar um épico real pela UI, revisar os avisos de cobertura e materializar;
    exibir o **veredito** do gate no `BreakdownPanel`.
