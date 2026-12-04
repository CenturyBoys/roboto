# Funções de hoje no novo modelo — mapa de convivência

> Documento de **design/conceito** (companheiro de [`conversa-frota.md`](conversa-frota.md)).
> **Status:** proposta, **não implementado**. Objetivo: pegar **todas** as funções do cockpit hoje
> e dizer **onde cada uma vive** no novo modelo — o que fica, renomeia, move, funde ou morre.

## 1. A chave: três camadas (os 3 substantivos são só UMA delas)

O modelo [Thread · Inbox · Rascunho](conversa-frota.md) é a **camada de conversa**. O produto tem
mais que conversa — então o alvo tem **três camadas** ortogonais:

```mermaid
flowchart TB
    subgraph CONVERSA
        Rasc["Rascunho<br/>forja issue"]
        Thread["Thread<br/>1 run"]
        Inbox["Inbox<br/>precisa de você"]
    end
    subgraph ESTRUTURA
        Mapa["Mapa<br/>issues · épicos · deps"]
    end
    subgraph OPERACAO["OPERAÇÃO"]
        Config["Config<br/>contas · modelos · régua"]
        Obs["Observabilidade<br/>Monitor · Custos"]
    end
    Rasc -->|produz| Mapa
    Mapa -->|driver / implementar| Thread
    Thread -->|bloqueio| Inbox
    Config -.rege.-> Thread
    Obs -.lê.-> Thread
```

*Legenda:* **Conversa** = onde você fala/decide (as 3 do outro doc) · **Estrutura** = o trabalho
planejado (o Mapa alimenta e é alimentado pelas threads) · **Operação** = o que configura (Config) e
o que mede (Observabilidade), ambos ortogonais à conversa. O driver e o gerente são **atores
automáticos** que convertem Estrutura em Threads e levantam Inbox — você não conversa com eles.

**Navegação-alvo (7 superfícies de topo):** `Frota` (lista de Threads) · `Inbox` · `Mapa` · `Nova`
(Rascunho) · `Custos` · `Monitor` · `Config`. No mobile, as 4 de alta frequência: Frota · Inbox ·
Nova · Custos.

## 2. Mapa função → novo modelo (por categoria)

Coluna **Mudança**: `fica` · `renomeia` · `move` · `funde` · `morre` · `cria`.

### 2.1 [INFRA / CONFIG] → camada **Operação (Config)**

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Régua de autonomia (careful/normal/free) | AutonomyControl (no Monitor) | **Config** | move | sai do Monitor (observar ≠ configurar); rege driver/gerente |
| Toggle "polir menores" | MinorsToggle (no Monitor) | **Config** (flags) | move | idem |
| Toggle "auto-merge" | AutoMergeToggle (no Monitor) | **Config** (flags) | move | merge segue **sempre humano** por padrão |
| Contas de provedor (CRUD, papéis, bloqueio, OAuth) | ProvidersPanel | **Config** (Contas e modelos) | fica | já entregue (tela única) |
| Roteamento de modelo por etapa | ProvidersPanel | **Config** (Contas e modelos) | fica | já entregue |
| Catálogo de modelos ao vivo | ProvidersPanel | **Config** | fica | — |
| Setup (tenant, repo, tokens, motor) | Setup.tsx | **Config** (Setup) | fica | — |
| Multi-backend: add/remover/trocar conexão | shell/ConnectDialog, lib/connections | **Chrome** (seletor de agente) | fica | é o "qual frota" — global, fora das 7 |
| Probar saúde de cada agente | AppShell/ContextBar | **Chrome** | fica | — |
| Auto-refresh (toggle 4s) | ContextBar | **Chrome** | fica | global |
| Instalar PWA / auto-update SW | Sidebar/main | **Chrome** | fica | global |

### 2.2 [ISSUE / ÉPICO] → camada **Estrutura (Mapa)**

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Listar / filtrar issues | IssuesList | **Mapa** | funde | o Mapa já é a entrada; lista vira uma vista do Mapa |
| Detalhe da issue (corpo + DoR) | IssueRefine | **Mapa** (detalhe do nó) | fica | abrir nó mostra corpo/DoR |
| Árvore/DAG (hierarquia + deps + xref) | IssueTree | **Mapa** | fica | o coração da Estrutura |
| Detectar ciclo de deps | IssueTree | **Mapa** | fica | aviso ⚠ |
| Destrinchar épico (propor sub-issues) | BreakdownPanel | **Mapa** → abre **Rascunho** | move | forjar sub-issues é Rascunho (engine-scoped) |
| Editar rascunho de breakdown / criar sub-issues | BreakdownPanel | **Rascunho** | move | output = issues no GitHub |
| **Driver de épico** (estado + disparar) | IssueTree | **Mapa** (ação no épico) | fica | ator **automático** → produz Threads + Inbox (ver [§driver](conversa-frota.md)) |
| Resolver `needs-human` | IssueTree botão | **cria Thread** + aparece na **Inbox** | renomeia | "resolver com o motor" abre uma Thread |

### 2.3 [RUN / EXECUÇÃO] → camada **Conversa (Frota + Thread)**

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Listar / filtrar execuções | ExecList | **Frota** (lista de Threads) | renomeia | "execução" = Thread |
| Abrir detalhe do run | ExecDetail | **Thread** | renomeia | a thread É o detalhe |
| Timeline (feed + steer + aprovações) | Timeline | **Thread** (a cara principal) | renomeia | vira a conversa |
| Chat overlay com o motor | Chat.tsx | — | **morre** | duplicata de steer → composer da Thread |
| Feed read-only | Feed.tsx | **Thread histórica** | morre | run encerrado = thread sem composer |
| Steer / interromper / encerrar | ExecDetail/Chat/Timeline | **Thread** (composer + header) | funde | um só steer; controles no header |
| Terminal ao vivo (iframe) | ExecDetail | **Thread** (aba "terminal") | fica | — |
| Diff do PR | ExecDetail | **Thread** (painel PR) | fica | — |
| Ver/aplicar proposta na issue | ExecDetail | **Thread** (ação) | fica | output de um run de refino |
| Retentar / cancelar | ExecDetail/ExecList | **Thread** header / **Frota** linha | fica | — |
| Reverter PR | ExecDetail | **Thread** | fica | abre PR de revert |
| Liberar push (falso-positivo secret-scan) | ExecDetail | **Thread** | fica | ação de desbloqueio |
| Disparar refino engine / implementar | IssueRefine | **cria Thread** (do Mapa/issue) | renomeia | é o nascimento de uma Thread |
| Custo / risco / tool-usage / sessões do run | ExecDetail | **Thread** (metadados) + **Custos** | fica | agregado vai pra Custos |

### 2.4 [CONVERSA / INTERAÇÃO]

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Aba "Interações" (fila de aprovações) | Interactions | **Inbox** | renomeia | agrega entre runs; badge = length(Inbox) |
| Responder aprovação (aprovar/recusar + motivo) | ApprovalCard | **Inbox** + **Thread** (inline) | funde | mesmo objeto, estado sincronizado |
| Card de decisão (3 tipos: call/opções/pergunta) | ApprovalCard | compartilhado Thread × Inbox | fica | — |
| Conversa rápida "cega" | IssueRefine | **Rascunho** (engine-scoped + web) | renomeia | **deixa de ser cega** — lê repo + internet |
| Chat com motor (sessão viva) | Chat.tsx | **Thread** composer | morre | ver 2.3 |

### 2.5 [REVIEW / PR] → **Mapa** (aba PRs) + gera Threads

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Listar PRs abertos | ReviewPr | **Mapa** (aba PRs) | fica | já entregue (unificado no Mapa) |
| Revisar PR (juiz deepseek) | ReviewPr | **Mapa** (ação) | fica | posta parecer como comentário |
| Corrigir PR conforme parecer | ReviewPr | **cria Thread** | renomeia | o "corrigir" abre um run |

### 2.6 [OBSERVABILIDADE] → camada **Operação (Monitor + Custos)**

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Saúde da frota (ativos/fila/falhas/dead-letters) | FleetMonitor | **Monitor** | fica | só observar (toggles de config saem — 2.1) |
| Execuções por estado (tabela) | FleetMonitor | **Monitor** / **Frota** | fica | — |
| Orçamento do mês (budget bar) | FleetMonitor/Costs | **Custos** | fica | — |
| Custo total + tokens | Costs | **Custos** | fica | — |
| Custo por execução / por chamada LLM | Costs | **Custos** | fica | — |

### 2.7 [OUTROS / CHROME]

| Função (hoje) | Componente | No novo modelo | Mudança | Nota |
|---|---|---|---|---|
| Badge de interações pendentes | Sidebar | **badge da Inbox** = length(Inbox) | renomeia | uma fonte da verdade |
| Drawer de nav (< lg) | Sidebar/ContextBar | **Chrome** | fica | — |
| Seletor de agente ativo (multi-backend) | AppShell | **Chrome** | fica | "qual frota" |
| Render Markdown / Mermaid | MarkdownView | infra de render | fica | interno |

## 3. O que MORRE, MOVE e NASCE (resumo)

```mermaid
flowchart LR
    Chat["Chat overlay"] --> X1["✗ morre"]
    Feed["Feed read-only"] --> X2["✗ morre<br/>(= Thread histórica)"]
    Toggles["autonomia + flags<br/>(no Monitor)"] --> Mv["➜ move p/ Config"]
    Cega["refino cego"] --> Nv["➜ vira Rascunho<br/>engine-scoped + web"]
    Inter["aba Interações"] --> Rn["➜ renomeia p/ Inbox"]
```

*Legenda:* **morrem** o Chat overlay e o Feed (viram a Thread) · **movem** os toggles de
autonomia/flags do Monitor para Config (observar ≠ configurar) · o refino cego **vira** Rascunho
engine-scoped+web · "Interações" **vira** Inbox. O resto **fica** onde está, só reenquadrado na
camada certa.

## 4. Decisões em aberto (precisam do dono)

1. **PRs: ficam no Mapa (aba) ou viram uma vista da Frota?** Hoje unificamos no Mapa; alternativa é
   tratar PR como estado da Thread do run que o abriu. (Recomendo: manter no Mapa por ora.)
2. **Lista de issues separada × só o Mapa:** matar `IssuesList` e deixar só o Mapa como entrada, ou
   manter uma vista-lista? (Recomendo: o Mapa com um modo-lista embutido.)
3. **"Nova" (Rascunho) é top-level ou vive dentro do Mapa** (botão "nova issue")? (Recomendo:
   top-level no mobile, botão no Mapa no desktop.)
4. **Mover autonomia/flags p/ Config** agora ou deixar no Monitor por familiaridade? (Recomendo:
   mover — Monitor vira observabilidade pura.)

## 5. Ordem sugerida (casada com as fatias de conversa)

As fatias de [`conversa-frota.md` §8](conversa-frota.md) cuidam da **camada de conversa**. Em
paralelo, a reorganização das outras camadas é barata (renome + mover superfícies, sem backend):

1. Camada de conversa — fatias 1→6 do outro doc (começa matando o Chat overlay).
2. **Config** — recolher autonomia + flags do Monitor para Config (já tem Contas e modelos lá).
3. **Mapa** — absorver `IssuesList` como modo-lista; manter driver/breakdown/PRs.
4. **Nav** — assentar as 7 superfícies (Frota/Inbox/Mapa/Nova/Custos/Monitor/Config).

Cada passo reduz confusão sozinho e não depende do seguinte.
