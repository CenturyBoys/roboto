# Frota — a tela principal vira uma LISTA DE CONVERSAS (uma linha por issue/épico)

> Documento de **design/conceito** (o *porquê* + o mockup de implementação). **Status:** proposta de
> UX, decisiva. Parecer do especialista; no projeto o veredito de UX manda
> ([UX via sub-agente](../responsabilidades.md)). Evolui o conceito aprovado
> [conversa-frota](conversa-frota.md): lá definimos que **1 run = 1 Thread**; aqui definimos como a
> **lista de topo** agrupa runs em **conversas por issue/épico** (inbox estilo Slack), com toggle
> `Por issue / Por run` para não perder o fallback de debug.

## 0. TL;DR decisivo

- **Nome da aba:** **Frota** (não "Execuções", não "Conversas", não "Threads"). Justificativa em §G.
- **Linha = conversa** (uma issue ou um épico), **não** uma run. Ordenação **inbox**: última
  atividade no topo, com uma **faixa "Precisa de você / Ao vivo"** fixada acima do resto.
- **Status da conversa = estado da FASE ATUAL** (a run mais recente da issue), com um **sufixo de
  histórico** quando houve falhas antes (ex.: `impl · falhou (2ª tentativa)`). Regra de precedência
  determinística em §A.
- **Toggle `Por issue · Por run`** no topo-direito da lista. `Por run` = exatamente a tabela crua de
  hoje (runs soltos), sem agrupar — fallback de debug. Default = `Por issue`.
- **Épico** é uma conversa com **cara própria** (ícone 📦, borda-accent, progresso `3/7 filhos`) e
  **não** mostra runs diretos — mostra agregado dos filhos. Clique abre a **épico-thread** (já existe).
- Clique em issue → **thread contínua** da issue. Deep-link `#/frota/482`. Voltar = volta pra lista
  **preservando scroll/filtro/toggle**.

## 1. Por que agrupar (o problema, em 1 quadro)

Hoje (lista de runs soltos) — 3 linhas são a **mesma** issue #469:

```
done    #469  impl     21h   181
failed  #469  impl     21h   180
done    #469  refine   22h   179       ← 179/180/181 = refino + 2 tentativas de impl da MESMA issue
done    #468  impl     22h   178
failed  #468  impl     22h   177
failed  #468  impl     1d    176 ·t1
```

O olho precisa **remontar** mentalmente qual run pertence a qual issue e em que ordem. A frota é uma
**fila de trabalhos** (issues), não uma fila de eventos (runs). A unidade de atenção do dono é a
**issue**: "o #469 já saiu do forno?" — não "o que foi a run 180?".

## A. Anatomia de uma linha de conversa (issue)

A linha condensa **N runs da issue** num único status legível. Layout de uma linha (desktop):

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ ◐  #469  Corrigir refresh de token no login                      🟢 vivo   ⚠ alto   21h │
│    impl · falhou (2ª tentativa) · worker travado                 3 fases · $0.42        │
└────────────────────────────────────────────────────────────────────────────────────────┘
  │    │    │                                                        │        │        └ timestamp (última atividade)
  │    │    └ título da issue (1 linha, trunca com …)                │        └ badges direita (vivo/risco)
  │    └ #N (mono, accent se vivo)                                   └ meta-linha: fase atual + estado + sinais
  └ avatar/ícone de FASE (◐ = fase em curso; ✓ done; ✕ failed; ⏸ travado)
```

**Os campos, da esquerda pra direita:**

1. **Ícone de fase + estado** (glifo único, carrega cor): o estado AGREGADO vira um glifo —
   `◐` em curso (running/queued/verifying), `✓` done, `✕` failed, `⏸` travado (stall sem resgate),
   `⏾` abandoned. A cor segue o token de status (verde/âmbar/vermelho/cinza), **nunca** o accent de
   marca (regra já estabelecida na fatia 2.1 do cockpit: status ≠ marca).
2. **`#N`** da issue, mono, e **título** da issue (fonte da verdade = GitHub; fallback em §I).
3. **Meta-linha (a "prévia", como o preview de msg do Slack):** `fase-atual · estado [· sufixo de
   tentativas] [· sinal de atenção]`. Ex.: `impl · falhou (2ª tentativa) · worker travado`;
   `refino · concluído`; `review · em curso`.
4. **Badges à direita:**
   - 🟢 **vivo** — existe run com `live=true` nessa issue (sessão interativa). Pulsa levemente.
   - ❗ **precisa de você** — há `interaction` pendente (approval/question/decision) OU run travado.
     Tem precedência visual sobre "vivo" (vermelho ganha de verde).
   - ⚠ **risco** — o **maior** risco entre as runs ativas da issue (alto > médio; baixo não mostra
     badge, para não poluir).
   - **timestamp** — `max(updated_at)` de todas as runs da issue, relativo (`21h`, `3d`).
5. **Segunda linha de meta (secundária, cinza):** `N fases · $total` — número de runs e custo somado
   de todas as fases. Clicável? Não; a linha inteira é o alvo de clique.

### A regra de "status da conversa" (determinística — o dev implementa isto)

> Uma issue com **refino done + impl failed** mostra qual estado? → **o estado da fase ATUAL
> (a run mais recente por `created_at`)**, NÃO um "pior estado" nem um "melhor estado". O dono quer
> saber *onde o trabalho está agora*.

Precedência para o **badge de atenção** (a faixa superior), que é ortogonal ao estado da fase:

```
atenção := há interaction pendente?  → ❗ "precisa de você"   (prioridade 1)
        := há run travado (stall)?    → ⏸  "travado"           (prioridade 2)
        := há run live?               → 🟢 "ao vivo"           (prioridade 3)
        := senão                      → (sem badge; vai pro corpo da lista)
```

Estado exibido na meta-linha (a "fase atual"):

```
fase  := run de maior created_at da issue        → agent dela = "impl"/"refino"/"review"/...
estado:= state dessa run                          → done/failed/running/...
sufixo:= se agent=impl e houve >1 tentativa de impl → "(Nª tentativa)" usando o attempt mais alto
sinal := se a fase atual é impl falhada e a próxima ação é humana → "· aguardando você" etc.
```

**Por que "fase atual" e não "pior/melhor":** é o único que responde "e agora?" sem mentir. Um
"done agregado" esconderia o impl falhado; um "failed agregado" esconderia que o refino foi bem. A
fase atual + o sufixo de tentativas conta a história curta e verdadeira numa linha.

## B. Épico como conversa (cara própria)

Épico **não tem runs diretos** — tem filhos, cada um com suas runs. A linha agrega os filhos:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 📦 #470  Onboarding Google (épico)                               🟢 driver ativo    4h   │
│    ███████░░░░  3/7 filhos concluídos · 1 em curso · 1 precisa de você    $1.84         │
└────────────────────────────────────────────────────────────────────────────────────────┘
  │                                                                  │
  │                                                                  └ barra de progresso + breakdown de filhos
  └ ícone 📦 + borda esquerda em accent (marca o "container"); o resto da linha é dessaturado 1 passo
```

**Diferenças visuais issue × épico (sem ler o texto):**

| sinal | issue normal | épico |
|---|---|---|
| ícone-líder | `◐/✓/✕/⏸` (estado de fase) | `📦` fixo |
| borda | nenhuma | **borda-esquerda accent** 2px (o único uso de accent na lista — marca "container") |
| corpo | fase atual + custo | **barra de progresso** `3/7` + breakdown de filhos |
| badge "vivo" | `🟢 vivo` (sessão) | `🟢 driver ativo` (o gerente/driver do épico está orquestrando) |
| clique | thread contínua da issue | **épico-thread** (já existe) |

**Agregação do épico (determinística):**
- progresso = `filhos com estado terminal done / total de filhos`;
- `precisa de você` do épico = OR dos filhos (se **qualquer** filho tem interaction pendente);
- risco do épico = **maior** risco entre filhos ativos;
- custo = soma dos custos de **todos** os runs de **todos** os filhos;
- timestamp = `max(updated_at)` entre filhos **e** o próprio driver.

**Trade-off escolhido:** o épico **não** expande inline (nada de acordeão com os 7 filhos na lista
principal). Justificativa: a lista é uma inbox — expandir quebra o ritmo de varredura e a ordenação
por atividade fica incoerente. Os filhos vivem **dentro** da épico-thread. (Se o dono insistir em
preview, a solução é um `▸` que abre um popover, não um push inline — mas o default é não expandir.)

## C. Ordenação e agrupamento

**Uma faixa fixa no topo + o resto por atividade.** Nada de múltiplos grupos colapsáveis (isso é
inbox de e-mail corporativo, não torre de controle). Dois blocos, só:

```
╭─ PRECISA DE VOCÊ · AO VIVO (2) ───────────────────────────────────────────── [ocultar] ╮
│ ❗ #482  Implementar refresh de token          aprovação pendente · risco ALTO   🟢  2m  │
│ 🟢 #477  Login Google — fallback user/pass     impl · em curso                   🟢  40s │
╰──────────────────────────────────────────────────────────────────────────────────────────╯

TODAS AS CONVERSAS · por última atividade
  ◐ #469  Corrigir refresh de token no login     impl · falhou (2ª tentativa)   ⚠ alto  21h
  ✓ #468  Ajuste de layout do cockpit            impl · concluído                        22h
  📦 #470 Onboarding Google (épico)              3/7 filhos · 1 precisa de você   🟢     4h
  ✓ #461  Documentar o motor de assinatura       refino · concluído                      1d
```

- **Topo (faixa "Precisa de você · Ao vivo"):** une interaction-pendente + travado + live. É a
  materialização da **Inbox** (§5 do conversa-frota) **dentro** da Frota — mesma fonte da verdade,
  mesmo badge de nav. Ordem interna: ❗ precisa-de-você antes de 🟢 vivo. Colapsável (`[ocultar]`),
  **estado persistido** por usuário.
- **Corpo:** `order by max(updated_at) desc`. Ponto. Sem agrupar por estado, sem agrupar por dia.
  (A noção "runs de hoje" é a visão **Por run** — §D.)

**Por que não agrupar por estado (done/failed/…):** a pergunta do dono é temporal ("o que mexeu?"),
não categórica. Agrupar por estado afunda o que acabou de mudar. A faixa superior já resolve o
"preciso agir"; o resto é cronologia pura. Decisão: **atividade desc, faixa de atenção fixa, mais nada.**

## D. O toggle `Por issue · Por run`

Canto superior direito da lista, ao lado da busca. Segmented control (primitivo que já existe no
cockpit):

```
┌ Frota ─────────────────────────────────────────── 🔍 buscar #  ┌ Por issue │ Por run ┐ ─┐
│                                                                 └──────────┴─────────┘  │
```

- **`Por issue`** (default): a lista de conversas descrita acima.
- **`Por run`**: **exatamente** a tabela crua de hoje — um run por linha, sem agrupar. É o fallback
  de debug; **não perde dado nenhum**. Mantém colunas atuais (`state · #issue · agent · idade · id ·
  tN`) e os mesmos filtros de estado. Esta visão é implicitamente "runs recentes/de hoje" (a janela
  atual da tabela), e deve dizê-lo num sub-rótulo: `runs individuais · mais recentes`.

```
Por run · runs individuais · mais recentes
  done    #469  impl     21h   181
  failed  #469  impl     21h   180
  done    #469  refino   22h   179
  done    #468  impl     22h   178
  failed  #468  impl     22h   177
  failed  #468  impl     1d    176 ·t1
```

**Persistência do toggle:** por usuário (localStorage/pref), para o dono que vive no modo debug não
reencontrar `Por issue` a cada reload. Deep-link carrega o parâmetro: `#/frota?view=run`.

**Trade-off:** NÃO fundir os dois num só com "expandir issue → ver runs". Mantém-se dois modos
explícitos porque o `Por run` tem semântica diferente (cronologia de eventos, não de trabalhos) e é
ferramenta de debug — fundir borraria as duas intenções.

## E. Busca e filtro (adaptação à lista de conversas)

A busca por número **melhora** no modo conversa: `#469` acha a **conversa** da issue (e, dentro dela,
você vê todas as runs). Buscar o **id de um run** (ex.: `181`) em modo `Por issue` deve **resolver
para a conversa da issue dona daquele run** e, idealmente, fazer scroll até a fase correspondente ao
abrir a thread. Em modo `Por run`, `181` acha a linha do run direto.

Filtros de estado (hoje: Todos / Ativos / Na fila / Concluídos / Falhas) **reinterpretados por
conversa** — o filtro casa contra o **estado da fase atual** da conversa:

```
🔍 #____              ┌ Todos ┆ Ativos ┆ Na fila ┆ Concluídos ┆ Falhas ┐     ┌ Por issue │ Por run ┐
                      └───────────────────────────────────────────────┘     └──────────┴─────────┘
```

- **Ativos** = conversas cuja fase atual está running/verifying **ou** que têm run live.
- **Falhas** = conversas cuja **fase atual** está failed (não "qualquer run já falhou" — senão tudo
  vira falha; o que importa é o estado atual). Uma issue com impl-falhado-agora cai aqui mesmo que o
  refino tenha dado done.
- **Concluídos** = fase atual done **e** sem fase posterior pendente.
- A faixa "Precisa de você" é um **filtro implícito sempre-visível** no topo; opcionalmente um chip
  extra `❗ Precisa de você` nos filtros para ver só eles.

**Decisão:** o filtro opera sobre o estado AGREGADO (fase atual), consistente com a coluna de status.
Mesma régua em `Por run`, mas aí casa run-a-run (o comportamento de hoje, intacto).

## F. Clique e navegação

- **Clique na conversa-issue** → abre a **thread contínua da issue** (feed por fases, que já existe).
  Deep-link: `#/frota/469`.
- **Clique no épico** → abre a **épico-thread** (já existe). Deep-link: `#/frota/epico/470` (ou
  `#/frota/470?tipo=epico` — escolha do router; o importante é ser distinguível).
- **Voltar** → volta pra lista **preservando**: scroll position, filtro ativo, toggle issue/run,
  estado colapsado da faixa. Botão `← Frota` no header da thread + gesto de swipe no mobile + tecla
  `Esc`.
- **Dentro do épico**, clicar num filho → empilha a thread do filho; `←` volta pra épico-thread, `←`
  de novo volta pra Frota (breadcrumb `Frota › 📦 #470 › #473`).
- **Deep-link direto** a uma run específica (vindo da Inbox ou de `Por run`): `#/frota/469?fase=181`
  abre a thread da issue e dá scroll até o card daquela fase.

## G. Nome da tela/aba — recomendo **Frota**

| candidato | a favor | contra | veredito |
|---|---|---|---|
| **Frota** | é o substantivo que já cunhamos (conversa-frota §2); é a lista de trabalhos da frota de agentes; curto; não colide com "Thread"/"Inbox" | exige a metáfora já internalizada | **ESCOLHIDO** |
| Conversas | casa com a metáfora de inbox | genérico, colide conceitualmente com Thread; some a ideia de "frota de agentes" | não |
| Threads | técnico-correto | jargão; e Thread já é o **item** (a tela de um run), não a lista | não |
| Execuções (atual) | status quo | é o nome do problema — sugere "lista de runs", que é justo o que estamos deixando de ser | **trocar** |

**Decisão:** **Frota**. A aba "Frota" é a lista de conversas; dentro dela cada item abre uma
**Thread**; a **Inbox** continua sendo o recorte acionável (e aparece como a faixa superior aqui). Um
único vocabulário com o conversa-frota. (Atualizar o rótulo do nav e o título da view.)

## H. Mobile (tela estreita — cards full-width)

Cada conversa vira um card full-width de 2 linhas. A densidade some em favor de toque:

```
╭─ Precisa de você · Ao vivo (2) ───────────────╮
│ ❗ #482  Refresh de token            🟢  2m   │
│    aprovação pendente · risco ALTO            │
├───────────────────────────────────────────────┤
│ 🟢 #477  Login Google                🟢  40s  │
│    impl · em curso                            │
╰───────────────────────────────────────────────╯

Todas as conversas
╭───────────────────────────────────────────────╮
│ ◐ #469  Corrigir refresh de token      ⚠  21h │
│    impl · falhou (2ª tentativa)               │
│    3 fases · $0.42                            │
├───────────────────────────────────────────────┤
│ 📦 #470  Onboarding Google             🟢  4h │
│    ███████░░  3/7 · 1 precisa de você         │
╰───────────────────────────────────────────────╯
```

- **Toggle `Por issue · Por run`:** vira um ícone/segmented compacto no header; em telas muito
  estreitas, entra no menu `⋯` junto com busca, pra não brigar com o título.
- **Badges:** no mobile prioriza 2 — o de atenção (❗/🟢/⏸) e o timestamp. Risco e custo descem pra
  terceira linha ou somem em telas minúsculas (custo é info de supervisão, não de pressa).
- **Alvo de toque:** card inteiro, min 56px de altura. Sem ações inline no card (aprovar etc. mora na
  Inbox/thread) — evita toque acidental destrutivo.
- **Faixa superior:** não colapsa automaticamente no mobile; é o que o dono quer ver primeiro.

## I. Riscos e armadilhas (com mitigação)

| risco | mitigação (decisão) |
|---|---|
| **Issue com 1 run só** — vale "agrupar"? | Sim: continua sendo uma conversa de 1 fase. Badge `1 fase` some (só mostra `N fases` se N>1). Clicar abre a thread com 1 card. Coerência > caso especial. |
| **Issue sem título carregado** (GitHub lento/off) | Fallback `#469 · (carregando título…)` e, se falhar de vez, `#469 · sem título`. Nunca linha em branco; o `#N` sempre identifica. Buscar título é lazy/cacheado; a lista **não** bloqueia esperando título. |
| **Épico vs issue ambíguo** | Fonte única: `/issues/tree` (`is_epic`). Se o tree não carregou, trata como issue normal (degrada para baixo, nunca inventa 📦). |
| **Performance de agrupar muitos runs** | Agrupamento é `group-by issue_id` + reduce (max created_at p/ fase, soma custo, max risco, OR atenção) — O(n) sobre os runs já carregados, memoizado por `issue_id`. Não refaz a cada render. Se o backend puder entregar já agregado por issue, melhor (um endpoint `/fleet/conversations`); mas o front consegue derivar do que já tem. |
| **"Fase atual" errada se relógios divergem** | Ordenar fase por `created_at` do run (monotônico no backend), com `id` como desempate (ids crescentes). Nunca por `updated_at` (muda sozinho). |
| **Faixa superior infla** (muitos pendentes) | Scroll interno na faixa com `max-height` (~3 itens) + "ver todos (N) na Inbox ↗"; nunca empurra o corpo pra fora da tela. |
| **Toggle perdido** | Persistir por usuário + refletir no deep-link; nunca resetar pra `Por issue` em reload. |
| **Status da conversa mente** (done escondendo impl-failed) | É justamente por isso que status = **fase atual** + sufixo de tentativas, nunca um agregado otimista. O corpo diz a verdade do "agora". |
| **SSE cai, badge 🟢 mente** | Mesma regra do conversa-frota §9: sem stream confirmado, o 🟢 degrada pra ⚪ "reconectando"; a lista não pinta vivo sem evidência. |
| **Épico gigante (muitos filhos)** trava a barra | Progresso é 1 número (`done/total`); breakdown limita a 3 categorias (concluídos / em curso / precisa-de-você). Nada por-filho na lista. |

## J. Resumo para o dev (o que implementar)

1. **Nova view `Frota`** substitui o rótulo "Execuções" no nav e no título.
2. **Reducer `runs → conversas`:** `group by issue_id`; por grupo derive `{fase_atual, estado,
   tentativas_impl, custo_total, risco_max, atencao, live, ultima_atividade, n_fases}`. Memoizar.
3. **`/issues/tree`** para marcar épicos e montar o agregado de filhos (épico não agrupa runs
   diretos; agrega os filhos).
4. **Componente `ConversationRow`** (issue) e `EpicRow` (épico) — glifo de fase, título, meta-linha,
   badges; borda-accent só no épico.
5. **Faixa superior "Precisa de você · Ao vivo"** = recorte (interaction-pendente ∪ travado ∪ live),
   mesma fonte da Inbox/badge-nav; colapsável e persistida.
6. **Toggle `Por issue · Por run`** (segmented), persistido por usuário + no deep-link; `Por run` =
   tabela crua atual, intacta.
7. **Busca** resolve `#issue` e `id-de-run` → conversa dona; **filtros** operam sobre a fase atual.
8. **Rotas:** `#/frota`, `#/frota/:issue`, `#/frota/epico/:id`, `?view=run`, `?fase=:runId`; voltar
   preserva scroll/filtro/toggle.
9. **Mobile:** cards full-width de 2 linhas, alvo 56px, toggle no `⋯`, faixa superior sempre aberta.
10. **Status = fase atual** (run de maior `created_at`), nunca agregado otimista; cor de status
    (verde/âmbar/vermelho/cinza), **nunca** accent (accent só marca épico/container).
```
---

## Reforma UI (dez/2026) — Fatias 1 e 2

Parecer de UX (sub-agente especialista) dividiu a reforma em 4 fatias. Entregues aqui:

### Fatia 1 — Título sempre presente
**Problema:** `/executions` não devolve o título da issue; o nome vinha só do `/issues/tree`, que
lista **apenas issues ABERTAS**. Run de issue fechada ou de PR (ex.: follow-ups fechados, PRs da
cascata) não achava nó → a lista mostrava `#557` cru, inconsistente com os que rodam.

**Correção (front-end):** cache acumulado de títulos por `issueId` (`frota.titles.v1` em localStorage),
alimentado de **todo `tree.nodes`** que já passou. `resolveTitle` encadeia `tree → cache → "Conversa #N"`
— nunca mais `#N` nu. Implementado em `lib/fleet.ts` (`resolveTitle`) + `lib/use-conversations.ts`
(`rememberTitles`).

### Fatia 2 — Agrupar conversas sob o épico
`groupConversations` passa a gravar `epicNumber` em cada filha (mapa inverso das arestas
`epic-child`/`subissue-native`). O `FleetNav` agrupa: cada **épico vira uma caixa colapsável**
(`EpicGroup`) com chevron `aria-expanded` + ícone + nome + progresso `fechadas/total` + badge
ao-vivo/precisa-de-você; filhas **indentadas** sob um trilho `border-l`. O que não tem épico vai em
**"Avulsas"** (`AvulsasGroup`, colapsado por default). Regras:
- **Buscando (`q`) ou sem épico nenhum → lista PLANA** (compat + resultados de busca planos).
- **Colapso persistente** por épico (`frota.epic.<id>`): épico **com filha ativa** nasce ABERTO; os
  demais colapsados (não deixa o rail quilométrico).
- Épicos ordenados por **atenção** (needsYou/live, próprio ou de alguma filha) e depois atividade.
- Acessibilidade: `aria-expanded`+`aria-controls` no header, `role="group"`+`aria-label` nas filhas,
  foco visível (`focus-visible:ring`), badge com `aria-label` textual (status não só por cor).

### Pendentes (próximas fatias)
- **Fatia 4** — fundo tileado "torre de controle" (grafo sutil, `background-repeat` fixo, opacidade
  0.04–0.06, texto sempre sobre superfície opaca) na thread.
- **Fatia 3** — thread com cara de chat (largura de leitura `~72ch`, mensagens ancoradas embaixo,
  auto-scroll só quando no fim + pílula "↓ novas", composer com Shift+Enter/IME, erro inline).

---

## Reforma UI (dez/2026) — Fatias 3 e 4 (thread estilo chat)

Toda a thread vive em `components/Timeline.tsx` (o `ExecDetail` só a envolve). Mudanças:

### Fatia 3 — Thread com cara de chat
- **Largura de leitura:** coluna central `max-w-[72ch] mx-auto` (header, bolhas e composer herdam) —
  acaba o texto atravessando a tela e o vazio à direita.
- **Ancorado embaixo:** a coluna usa `mt-auto` dentro do container rolável → com pouca mensagem elas
  assentam perto do composer (cara de chat), não no topo com um vazio enorme embaixo.
- **Auto-scroll só quando no fim:** gruda no fundo enquanto `stuck`; se o usuário rolou pra cima lendo
  histórico, aparece a pílula "↓ novas mensagens" (não sequestra a leitura).
- **Bolhas OPACAS** (`bg-surface`, cantos `rounded-2xl rounded-tl-sm`): o tile do fundo nunca vaza sob
  o texto → contraste AA garantido.
- **Composer:** `<textarea>` auto-grow (até ~5 linhas); **Enter envia, Shift+Enter quebra linha**, não
  envia durante composição IME (`isComposing`), ignora `repeat`; botão Enviar sempre visível.
- **Erro inline PERSISTENTE** (`role="alert"` + "tentar de novo"), não toast efêmero; o texto fica no
  campo p/ reenviar.
- **Empty-state:** bloco centrado (⚡ + "Conversa iniciando… o motor vai falar aqui") em vez de área
  branca.

### Fatia 4 — Fundo tileado "torre de controle"
SVG data-uri (grafo técnico sutil: nós + arestas + um alvo — NÃO corações do WhatsApp) como
`background-image` do PRÓPRIO elemento rolável (`backgroundRepeat: repeat`): fica parado enquanto as
mensagens rolam por cima (sensação infinita). Alpha baixo (stroke `0.14` / fill `0.22` na cor `#3a4760`,
afinado no 2º parecer de UX — o 0.45 inicial lia como "grade azul"); texto sempre sobre bolha opaca,
nunca sobre o tile. Tunável na constante `THREAD_TILE`.

### Validação (2 passadas do sub-agente de UX)
A espec guiou a 1ª implementação; a tela final voltou pro sub-agente, que validou contra o código real e
apontou ajustes — **todos aplicados**: tile mais sutil; **superfícies de texto opacas** (bolha humana/
alerta, card e header de fase — antes translúcidas, o tile vazava sob o texto); **foco visível** em todo
controle operável (composer, toggles, "↓ novas", "tentar de novo"; os `<Button>` já têm `ring-ring`);
**reduced-motion** nos pontos de "digitando"; histerese do auto-scroll `40→80px`; classe morta `md `
removida. tsc limpo, vitest 90 passed, build ok.

**Dívida registrada (nice-to-have):** hora por mensagem (o `DisplayItem` do feed não carrega timestamp
barato) e agrupamento visual por autor (space-y variável) — hoje `gap-3` uniforme.

---

## Avatar de status (Potter) + descrição em tela própria (dez/2026)

### Avatar pixel-art tingido pelo status
Ideia do dono: o "pontinho" de status (azul/vermelho) vira um **avatar pixel-art do Potter** — token
tipo "dado" com o raio ⚡ **vazado** (`fill-rule: evenodd`) desenhado em `currentColor`, então a cor do
status "passa a máscara". Componente `components/ui/status-avatar.tsx` (`StatusAvatar`), usado onde havia
os dots: **Frota (ConvItem)** e **header de fase na thread**. Status segue legível por TEXTO ao lado (cor
nunca é o único sinal); épico usa `accent`. O glyph é trocável por um pixel art mais fino sem mexer nos
callers — só o arquivo do componente.

### "Ver mais" da issue → tela própria
A descrição refinada é grande e inchava a thread quando expandia inline. Agora o preview no card de topo
é **sempre curto** (`line-clamp-3`) e **"ver descrição completa ↗"** abre um **overlay** (`role="dialog"`)
com título + corpo roláveis — mesmo padrão dos overlays de Terminal/Diff/Aplicar do `ExecDetail`.

---

## Thread full-bleed (dez/2026) — redesenho

A thread deixou de ser um `<Card>` (border + bg-surface + p-4) e virou **superfície full-bleed** que
preenche o `#main-content`. Mudanças (parecer do sub-agente de UX):
- **Sem card, sem título** "Thread · issue inteira". O header de 1 linha do `ExecDetail` (#id · TÍTULO
  da issue truncado · agente · status · risco · ⋯) já diz o que é.
- **Terminal / Diff / Detalhes** mudaram-se pro menu **⋯** (header minimalista).
- **Fundo tileável "radar/constelação"** (`THREAD_TILE`): dominante são PONTOS (poeira de luz clara
  `#93a3c4` @0.07; linhas/anel/crosshair @0.05) — pontos não têm direção (não lê como "grade", o erro
  do tile anterior); linhas curtas/diagonais/interiores (não tocam a borda → emenda imperceptível).
  Tile 220×220, `background-repeat` no elemento rolável (fica parado, mensagens rolam por cima). Texto
  SEMPRE sobre bolha opaca (`bg-surface`) → o tile nunca toca a letra (AA).
- **Custo** = chip muted no rodapé do composer (`timeline-cost`). **Interromper/encerrar** = **live bar**
  (`role="status"`) só quando ao vivo, acima do composer.
- A11y: superfície `role="log" aria-live="polite"`; foco visível (ring) nos controles; reduced-motion
  nos pulsos; ⋯ com `aria-haspopup="menu"`.
