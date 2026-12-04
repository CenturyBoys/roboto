# Conversa com a frota — UM conceito (Thread · Inbox · Rascunho)

> Documento de **design/conceito** (o *porquê* e o alvo de UX). **Status:** proposta aprovada em
> direção, ainda **não implementada** — ver §8 (fatias de migração). Parecer do especialista de UX;
> no projeto, o veredito de UX manda ([UX via sub-agente](../responsabilidades.md)).

## 1. O problema: 5 palavras para 3 coisas

Hoje o produto fala **5 palavras** para o que, no fundo, são **3 conceitos**:

| Palavra atual | Realidade |
|---|---|
| "Interações" (aba) | fila do que **bloqueia você** (agrega entre runs) |
| "Chat com o motor" (overlay) | **o mesmo** steer que já existe no run |
| "Timeline" (no run) | a **conversa do run** (feed + steer + aprovações) |
| "Feed" (read-only) | a conversa do run em estado **histórico** |
| "Refino" (cego) | **antes** de existir um run — forjar a issue |

Resultado: duas caixas de steer idênticas, aprovações aparecendo em dois lugares, e nomes que não
deixam claro *quem fala* (motor? co-piloto? gerente?). O conceito está fragmentado.

## 2. A metáfora única — três substantivos

**Cada run é UMA _Thread_. A _frota_ é a lista de threads. A _Inbox_ é o que a thread precisa de
você. O _Rascunho_ é antes de existir thread.** Só isso existe como conceito de topo.

```mermaid
flowchart LR
    Rascunho["Rascunho<br/>forja de issue"] -->|produz| Issue["Issue<br/>DoR / DoD"]
    Issue -->|implementa| Thread["Thread<br/>1 run = 1 conversa"]
    Frota["Frota<br/>lista de threads"] --> Thread
    Inbox["Inbox<br/>precisa de você"] -.atalho.-> Thread
```

*Legenda:* Rascunho = conversa pré-issue (§6) · Thread = a conversa de um run (§4) · Inbox = fila
acionável entre runs (§5) · a seta tracejada = a Inbox só faz **deep-link** para dentro das threads.

**Matamos as palavras redundantes:** "Timeline", "Feed", "Chat com o motor" e "aba Interações" não
existem mais como conceitos — são a Thread (em dois estados) ou a Inbox vista de longe.

## 3. O que é salvo × o que é efêmero (honestidade)

Tudo pendura num `run`. O que o backend **guarda de verdade** é pouco e explícito:

```mermaid
flowchart LR
    Run["run (execução)"] --> SE["session_event<br/>DURÁVEL"]
    Run --> IT["interaction<br/>DURÁVEL"]
    Run --> LC["llm_call<br/>custo"]
    SE --> M["message · texto do motor"]
    SE --> T["tool_call · só o NOME"]
    SE --> U["user · seu steer"]
    EF["raciocínio · args · resultado"] -.NÃO salvo.-> Run
```

*Legenda:* `session_event` = feed append-only · `tool_call` guarda só o **nome** da ferramenta
(ex.: Read/Edit/Bash), nunca os argumentos nem o resultado · raciocínio ("thinking") é **efêmero**.

**As 3 perguntas do dono, respondidas:**

- **(a) O que exibir no chat:** `message` (markdown), seu `user` (steer), `tool_call` (só o nome,
  agrupado) e os cards de `interaction`. O "pensando…" aparece **ao vivo** mas evapora.
- **(b) O que fica salvo:** exatamente os `session_event` + as `interaction`. **Não** salva
  raciocínio, nem **args/resultado** de ferramenta.
- **(c) Mensagens/uso de ferramenta do Claude/Codex aparecem e salvam?** Mensagens: **sim** (voltam
  iguais no histórico). Ferramentas: **só o nome** (args nunca — exceto os que uma _aprovação_
  capturou naquele instante, que ficam no card dela). Raciocínio: ao vivo e some.

**A UI admite o buraco** (confiança enterprise): rodapé `ⓘ só o nome das ações é guardado ·
raciocínio não é salvo`; e, no histórico, um placeholder `· raciocínio do motor (não persistido) ·`
onde ele ocorreu — nunca fingir que não existiu.

## 4. A Thread — a "cara de chat"

Uma thread é um stream de turnos **por autor**, com cards de ação **inline**, e um composer no rodapé
— mas o composer e os controles só existem enquanto a sessão está **viva**.

```
#482 · Implementar refresh de token                  🟢 vivo
worker: claude-code        [ Interromper ]  [ Encerrar ]   ← controles no HEADER (longe do "enviar")
──────────────────────────────────────────────────────────
🟣 worker · claude-code     Vou ler o módulo de auth.
   ⚙ 6 ações · Read, Grep, Edit, Bash …  ▸               ← tool_calls agrupados/colapsados (só o nome)
🟣 worker                   Achei o bug: refresh não trata 401.
┌ APROVAÇÃO · risco ALTO ───────────────────┐
│ Bash  rm -rf dist/ && npm run build         │             ← interação = CARD DE AÇÃO inline
│         [ Recusar ]      [ Aprovar ação ]   │
└──────────────────────────────────────────────┘
🧑 você                     Use pnpm, não npm.              ← seu steer (session_event kind=user)
🟠 gerente · sonnet (auto)  Worker travou; assumi.          ← participante automático, cor/selo distintos
🟣 worker está pensando ·••                                 ← efêmero, só ao vivo
──────────────────────────────────────────────────────────
💬 Falar com o worker (ao vivo)…                [ Enviar ]
ⓘ só o nome das ações é guardado · raciocínio não é salvo
```

**Quatro autores, distintos por cor/avatar/selo** — a cor carrega o significado, nunca só o texto:

```mermaid
sequenceDiagram
    participant V as 🧑 você
    participant W as 🟣 worker
    participant G as 🟠 gerente auto
    participant S as ⚙ sistema
    W->>W: lê repo, edita
    W-->>V: proposta
    V->>W: steer "use pnpm"
    Note over W,S: worker trava
    G->>G: assume e resolve
    S-->>V: "gerente agiu sozinho"
```

*Legenda:* você (direita, azul) fala via composer · worker (roxo) é o motor que você orienta ·
gerente (âmbar, selo **automático**) assume sozinho ao travar — **você não fala com ele** · sistema
(cinza, centralizado) marca start/stop/erro. O composer sempre diz **"falar com o worker"**.

**Vivo × histórico** — mesma thread, dois estados (sem tela "Feed" separada):

```mermaid
stateDiagram-v2
    [*] --> Vivo
    Vivo --> Historico: encerrar
    Vivo --> Vivo: steer / aprovar
    Historico --> Vivo: reabrir
    note right of Vivo
        composer ativo · 🟢 · "pensando…"
    end note
    note right of Historico
        sem composer · ⚪ · só releitura dos durables
    end note
```

## 5. A Inbox — "precisa de você"

Agrega **só o que bloqueia você**: `interaction` pendente (approval/question/decision) de todas as
threads + runs **travados** (stall sem resgate). Nada informativo — Inbox é 100% acionável.

```
┌ Inbox · precisa de você (3) ────────────────────────────┐
│ 🔴 APROVAÇÃO · risco ALTO        #482 · token-refresh    │
│    Bash: rm -rf dist/ && npm run build                   │
│    [ Recusar ]  [ Aprovar ]  [ Abrir thread ↗ ]          │
│ 🟡 PERGUNTA                      #477 · login-google     │
│    "Mantenho o fallback user/pass?"   [ Responder… ] [↗] │
│ ⏸ RUN TRAVADO                    #501 · pwa-cache        │
│    worker idle 6 min              [ Retomar ]       [↗]  │
└──────────────────────────────────────────────────────────┘
```

**Inbox × aprovação inline = o MESMO objeto em dois lugares** — e tudo bem, porque a Inbox é
explicitamente "atalhos para pontos dentro das threads". Para não parecer duplicata:

1. **Resolver num lugar reflete no outro na hora** (mesmo objeto, mesmo estado): respondeu na Inbox →
   o card inline da thread vira `✓ respondido por você`.
2. **Narrativa diferente:** Inbox = card enxuto fora de contexto (pressa); inline = o mesmo card no
   meio da conversa (contexto).
3. **Badge do nav = `length(Inbox)`** — uma única fonte da verdade; zera quando a Inbox zera.

Pode-se **agir direto da Inbox** (aprovar sem abrir a thread), com "Abrir thread" sempre presente;
risco ALTO exige abrir a thread (gate extra).

## 6. O Rascunho — forja de issue (engine-scoped + web, NÃO cego)

> **Correção do dono sobre a proposta original:** o refino **não** deve ser "cego". Para uma boa
> conversa sobre o que construir, o agente precisa **ver o projeto todo** e **acessar a internet** —
> é um nível **firme** (tier forte, engine-scoped). Alinha com
> [issue-forming engine-scoped](../trilha-i-roteamento.md) + busca web harness-driven.

O Rascunho é onde a ideia vira uma **issue boa** (DoR/DoD) **antes** de existir um run. É conversa,
mas o resultado é uma **issue** — nunca mexe em código. Por isso vive no fluxo "Nova issue", **não**
na lista de threads.

```mermaid
flowchart LR
    H["🧑 você"] -->|conversa| R["Rascunho<br/>engine-scoped · tier forte"]
    R -->|lê| Repo["repositório<br/>(contexto real)"]
    R -->|busca| Web["internet<br/>(harness-driven)"]
    R -->|gera| Issue["Issue<br/>DoR / DoD"]
    Issue -.vira thread ao implementar.-> Frota["Frota"]
```

*Legenda:* o Rascunho **lê o repo** (contexto real do projeto, não chat cego) e **pesquisa a web**
quando o harness decide que precisa · produz uma issue pronta · só então, ao implementar, nasce uma
**Thread** (§4). A caixa é visualmente distinta (sem avatar de motor-worker) e deixa claro que o
resultado é uma issue, não código.

## 7. Co-piloto × gerente × worker — não são chats, são autores

Não existem três conversas; existem **três autores numa thread** (§4). A distinção é inteiramente de
atribuição visual + o fato de o **composer só falar com o worker**. O gerente nunca ganha caixa de
texto própria (o modelo de dados não suporta "conversar com o gerente"); na primeira vez que ele
aparece, uma linha de **sistema** explica que ele agiu sozinho.

## 8. Migração — fatias, menor risco primeiro

```mermaid
flowchart LR
    F1["1 · mata overlay Chat"] --> F2["2 · renomeia<br/>Thread / Inbox"]
    F2 --> F3["3 · autores<br/>cor + selo"]
    F3 --> F4["4 · unifica<br/>aprovações"]
    F4 --> F5["5 · honestidade<br/>de persistência"]
    F5 --> F6["6 · Rascunho<br/>engine-scoped + web"]
```

1. **Mata a duplicata de steer** — remove o overlay "Chat com o motor"; steer só no composer da
   Thread. Maior alívio, risco ~zero, sem backend novo.
2. **Renomeia** — Timeline→**Thread** (cara principal do run), Feed→Thread histórica (composer some),
   aba Interações→**Inbox**. Só renome + estado.
3. **Autores** — cor/avatar/selo worker/gerente/você/sistema + selo "automático".
4. **Unifica aprovações** — mesmo card inline × Inbox, estado sincronizado.
5. **Honestidade de persistência** — tool_calls colapsados + rótulos "só o nome é guardado" +
   placeholder de raciocínio não-persistido.
6. **Rascunho engine-scoped** — forja de issue que lê o repo + web (§6), isolada no fluxo "Nova
   issue". (Maior esforço: mexe no backend do refino — por isso por último.)

Cada fatia reduz confusão sozinha e é entregável sem a seguinte.

## 9. Riscos e mitigação

| Risco | Mitigação |
|---|---|
| Achar que **perdeu** raciocínio/args ao reabrir | placeholder honesto "não persistido" + rodapé |
| **Clicar "Encerrar" achando que envia** | controles no header (desktop) / atrás de `⋯` (mobile), longe do composer |
| **Aprovar sem contexto** da Inbox | card mostra tool+args + "Abrir thread" sempre; risco ALTO força abrir |
| **Duplicata** Inbox × inline | mesmo objeto, estado sincronizado; Inbox enquadrada como "atalhos" |
| Achar que **conversa com o gerente** | selo "automático" + linha de sistema + composer "falar com o worker" |
| Confundir **Rascunho** com run | caixa distinta + "lê o repo, não código" + CTA "Transformar em issue" |
| SSE cai e o "ao vivo" **mente** | header degrada p/ ⚪ "reconectando…"; nunca 🟢 sem stream confirmado |

## 10. Resumo executivo

Três substantivos: **Thread** (o run inteiro, estilo chat, ações inline), **Inbox** (o que bloqueia
você, atalhos para dentro das threads) e **Rascunho** (forja de issue **engine-scoped + web**, caixa
separada). Mata-se o overlay-Chat e o Feed (viram a Thread) e renomeia-se "Interações" → Inbox. No
chat exibe-se mensagem + steer + nome-de-ferramenta + cards de interação; salva-se exatamente os
durables; raciocínio e args/resultado **não** persistem — e a UI diz isso na cara. Começa-se matando
a duplicata de steer: maior alívio pelo menor risco.
