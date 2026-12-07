# 5. Merge & fila de PR — PR aprovado → mergeado, resolvendo a fila

**Objetivo:** fechar o laço no ÚLTIMO degrau — levar um PR **aprovado** até o merge, resolvendo
sozinho a fila de PRs (um PR que mergeia deixa o próximo `behind`/conflitante). O merge é **gate
humano por padrão (D7)**; com `ROBOTO_AUTO_MERGE=1` o fleet assume o merge — mas **nunca** mergeia o
que não está verificado: resolução de máquina sempre passa por review.

Código: `src/roboto/app/automerge.py` (`should_automerge`, `process_automerge_tick`),
`src/roboto/app/conflict_resolve.py` (`resolve_conflict`, `has_conflict_markers`,
`process_conflict_tick`), `src/roboto/github/app.py` (`pr_mergeable_state`, `update_pr_branch`,
`merge_pr`), `src/roboto/app/git_ops.py` (`merge_base_into_head`, `merge_abort`), amarração em
`src/roboto/runtime.py`.

> **Por que isto existe (lição do #515/#528/#530):** o auto-merge antigo era **one-shot e corria com
> a CI** — disparava no review ASSUMINDO CI verde; o check externo (`verify`) ainda rodava → `405` →
> "mergeie manual" → o PR **encalhava mudo**. E não havia mecanismo de fila: #527 mergeava e deixava
> #528/#530 em conflito, parados pra sempre. Este fluxo substitui tudo isso por um laço idempotente
> e persistente.

## Como a review ENTRA aqui

No fim do code review (fluxo 3), quando aprova e `ROBOTO_AUTO_MERGE` está ligado, o ciclo **não
mergeia inline**: grava `approved=True` no `pr_state` (migration `0015`). Isso é o **gate** — o laço
abaixo só toca PR que o fleet aprovou. O merge de verdade vira responsabilidade do laço periódico.

## O laço (a cada 90s, por PR aberto aprovado)

```mermaid
flowchart TD
    start([PR aberto, approved=true]) --> merged{já<br/>mergeado?}
    merged -->|sim| skip[skip]
    merged -->|não| tries{falhou<br/>N× (5)?}
    tries -->|sim| esc[ESCALATE<br/>comenta no PR + para<br/>zera approved]:::human
    tries -->|não| state{mergeable_state?}

    state -->|clean| merge[MERGE squash]
    state -->|behind / dirty / blocked| upd[Nível 1:<br/>update-branch]
    state -->|unstable / unknown<br/>CI rodando| wait[wait<br/>próximo tick]

    upd --> updres{resultado}
    updres -->|updated<br/>só-behind/trivial| recicla[CI re-roda →<br/>volta ao laço]
    updres -->|422 conflito<br/>de conteúdo| n2[Nível 2:<br/>enfileira agent=conflict]
    updres -->|erro| conta[conta tentativa]

    n2 --> motor[process_conflict_tick:<br/>git merge base + MOTOR<br/>resolve os marcadores]
    motor --> guard{sobrou<br/>marcador?}
    guard -->|sim OU motor falhou| abort[merge --abort<br/>+ ESCALATE]:::human
    guard -->|não| push[commit + push<br/>zera approved]
    push --> review[volta pro REVIEW<br/>reviewer ≠ autor + CI]:::human
    review --> start

    merge --> done([PR MERGEADO]):::ok

    classDef human fill:#ffe9b3,stroke:#d9a400,color:#000;
    classDef ok fill:#c9f7c5,stroke:#2e9e2e,color:#000;
```

## Os três níveis (decididos em ordem por `should_automerge`)

| `mergeable_state` | Veredito | Comportamento |
|---|---|---|
| — (não aprovado / já mergeado) | `skip` | o laço nem toca |
| `clean` | `merge` | mergeia (squash) |
| `behind` / `dirty` / `blocked` | **Nível 1** `update` | `update-branch` (merge da base na head); GitHub resolve só-behind e conflito **trivial** |
| `dirty` + update-branch 422 | **Nível 2** `conflict` | enfileira `agent="conflict"`; o **motor** resolve os marcadores |
| `unstable` / `unknown` | `wait` | CI ainda rodando — re-tenta no próximo tick |
| falhou ≥ 5× | `escalate` | comenta no PR + para de insistir (pede humano) |

- **Nível 1 (`#374`)** — a maioria da fila: um merge na base deixou o PR atrás. `update-branch`
  resolve "só-behind" e índices de doc triviais. Caso real: `#528` (conflito só no índice de doc).
- **Nível 2 (`#376`)** — conflito de **conteúdo** real (mesmas linhas, ou colisão semântica como o
  número de ADR do `#530`). O motor edita os marcadores com o prompt `CONFLICT_SYSTEM`.

## Invariantes duros (merge errado é PIOR que PR parado)

1. **Nunca empurra com marcador restante** — após o motor editar, `has_conflict_markers` relê os
   arquivos do disco; sobrou `<<<<<<<`/`=======`/`>>>>>>>` → `git merge --abort` + escala. Não existe
   force-push de um conflito pela metade.
2. **Resolução de máquina SEMPRE passa por review** — o `process_conflict_tick` **zera `approved`**
   depois de empurrar, então o ciclo normal (review ≠ autor + CI) valida antes de qualquer merge. A
   máquina resolve; o harness verifica.
3. **Só toca PR aprovado pelo fleet** (`approved=True`) — o auto-merge não decide sobre PR de humano
   ou de bot; o gate é a aprovação do próprio review.

## Toggle & segurança

- `ROBOTO_AUTO_MERGE` (default **OFF**, decisão do dono): OFF = merge 100% humano (D7); ON = o fleet
  fecha o laço. Vem do `app_config` (banco), aplicado ao `os.environ` no boot.
- O laço do Nível 2 **só sobe com o motor presente** (preflight `✓ motor`) — sem CLI, não há como
  resolver conflito, então nem liga (não finge que trabalha).
- Determinismo primeiro: `should_automerge` e `has_conflict_markers` são **puros e testados**; o
  motor (LLM) só edita o conteúdo do conflito, atrás do Protocol `ConflictResolver`.

## Relação com as trilhas

Detalhe operacional e de runtime em [`trilha-k-runtime.md`](../trilha-k-runtime.md) (§4e). A resiliência
"nunca falha mudo" é a mesma do watchdog/reaper (trilha K) e do gate de review (trilha H/D).
