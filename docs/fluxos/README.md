# Fluxos do roboto — refinamento, implementação, code review, breakdown e merge

Visão geral dos **grandes fluxos** do sistema, como funcionam hoje (código real) e onde estão
os gates. Um documento por etapa:

1. [Refinamento](01-refinamento.md) — ideia → issue acionável (DoR).
2. [Implementação](02-implementacao.md) — issue → branch → PR.
3. [Code review](03-code-review.md) — PR → veredito → correção.
4. [Breakdown de épico](04-breakdown-epico.md) — épico → sub-issues (bom julgamento).
5. [Merge & fila de PR](05-merge-e-fila-de-pr.md) — PR aprovado → mergeado, resolvendo a fila
   (humano por padrão; auto-merge resiliente sob `ROBOTO_AUTO_MERGE`).

Dois princípios atravessam tudo (AGENTS.md): **determinismo primeiro** (código no roteamento; LLM só
no julgamento/geração) e **output do modelo = proposta; política determinística decide**.

## Ciclo ponta a ponta

```mermaid
flowchart LR
    ideia([Ideia / pedido humano]):::human
    subgraph R[1. Refinamento]
      conv[conversa ou engine-scoped]
      gateDoR{DoR + juiz<br/>semântico}
      ok{{OK humano}}:::human
    end
    issue[(Issue no GitHub<br/>DoR completo)]
    subgraph I[2. Implementação]
      ready{Gate de<br/>prontidão}
      tier[right-sizing<br/>do modelo]
      motor[motor edita repo<br/>+ verify shift-left]
      pr[(PR aberto)]
    end
    subgraph CR[3. Code review]
      rev{review<br/>reviewer ≠ autor}
      corr[correção<br/>com feedback]
    end
    subgraph M[5. Merge & fila de PR]
      am{auto-merge<br/>ligado?}
      niveis[merge / update-branch /<br/>motor resolve conflito]
    end
    mergeH{{Merge humano<br/>D7}}:::human

    ideia --> conv --> gateDoR -->|aprovado| ok -->|materializa| issue
    gateDoR -->|reprovado| conv
    issue --> ready
    ready -->|incompleta| issue
    ready -->|pronta| tier --> motor --> pr --> rev
    rev -->|reprovado| corr --> motor
    rev -->|aprovado| am
    am -->|não (default, D7)| mergeH
    am -->|sim| niveis

    classDef human fill:#ffe9b3,stroke:#d9a400,color:#000;
```

O **merge é humano por padrão** (D7): aprovado pelo review, o PR fica OPEN aguardando o humano. Com
`ROBOTO_AUTO_MERGE=1`, o [fluxo 5](05-merge-e-fila-de-pr.md) fecha o laço (resolução de máquina ainda
passa por review). Épico largo passa antes pelo [breakdown](04-breakdown-epico.md).

## Máquina de estados do run (orquestrador)

Todo trabalho é um `Run` persistido (`src/roboto/orchestrator/model.py` → `RunState`). O estado é a
verdade recuperável: em restart, o lease expira e o sweeper re-enfileira.

```mermaid
stateDiagram-v2
    [*] --> QUEUED: evento (webhook/Telegram) → insert_run_if_absent
    QUEUED --> RUNNING: claim_next_queued (FOR UPDATE SKIP LOCKED)
    RUNNING --> WAITING: precisa de humano (DoR falhou / pergunta do motor, D24)
    WAITING --> QUEUED: humano respondeu / completou
    RUNNING --> VERIFYING: review aprovou
    RUNNING --> FAILED: estourou tentativas / erro
    VERIFYING --> DONE: (merge humano / confirmação)
    QUEUED --> ABANDONED: lease repetidamente estourado (sweeper)
    FAILED --> [*]
    DONE --> [*]
```

Agentes (coluna `agent` do run, roteados por `claim_next_queued(agent=...)`):
`triage` · `refiner` · `refine` · `scope` · `impl` · `review`.

## Processos que sustentam os três fluxos (fáceis de esquecer)

Além das três etapas, estes processos existem hoje e aparecem nos documentos:

| Processo | Onde | Papel |
|---|---|---|
| **Triagem** (`issues:opened` → `triage`) | `github/webhook.py` | classifica issue nova recém-aberta |
| **Gate de prontidão (DoR)** | `agents/review.py:check_issue_readiness` | barra issue-esqueleto antes do dev (tier 1, sem LLM) |
| **Verify shift-left** | `app/verify.py` | erros de tipo introduzidos, ANTES do PR (code-intel/tsgo) |
| **Right-sizing de modelo** | `app/tiering.py:classificar_tier` | tarefa grande → Sonnet; pequena → Qwen (determinístico) |
| **Correção dirigida por review** | `app/correction.py:correction_cycle` | re-implementa com o feedback até aprovar/teto |
| **Second brain (memória)** | `store.recall` (FTS, sem LLM) | injeta fatos/decisões no refino |
| **Interação humana no meio do run (D24)** | `app/engine_loop.py:drive_turn` | motor pergunta → Telegram → resposta retoma |
| **Observabilidade / cockpit** | `session_event`, `set_execution_pr` | feed ao vivo + PR/diff no console (trilha O) |
| **Metering de token** | `app/metering.py:MeteredGateway`, `record_llm_call` | custo por execução (trilha L) |
| **Outbox / efeitos** | `enqueue_effect("telegram_notify")` | status volta pro Telegram de quem pediu (D30) |
| **Recuperação** | `claim_next_queued` + lease + sweeper | run keyed no banco; reprocessa sem perder |

## O que ainda NÃO existe (lacunas conhecidas)

- **Auto-atribuição da issue ao pegar a tarefa** — hoje o assignee é só filtro de opt-in, o bot não
  se marca como responsável. → issue [roboto#150](https://github.com/CenturyBoys/roboto/issues/150).
- **Re-review com contexto completo do PR** — o review é stateless (só o diff), cego aos comentários
  e reviews anteriores; dismissal de review não re-dispara. → issue
  [roboto#151](https://github.com/CenturyBoys/roboto/issues/151).

> Mantenha estes documentos em dia **no mesmo PR** que muda o fluxo (doc-in-sync, AGENTS.md §5).
