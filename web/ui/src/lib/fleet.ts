import type { Execution, IssueGraph } from '@/types'

// A FROTA como lista de CONVERSAS (conversa-frota): cada issue/épico é UMA conversa que agrupa seus
// runs (refino→impl→…). Deriva do /executions + /issues/tree + /costs + /interactions — sem endpoint
// novo. O status da conversa = o estado da FASE ATUAL (run mais recente), nunca um agregado otimista.

export type Conversation = {
  issueId: string
  title: string
  isEpic: boolean
  latestRunId: number // abre a thread contínua da issue
  phaseAgent: string // agente da fase atual (refine/impl/review/…)
  phaseState: string // estado da fase atual (done/failed/running/…)
  attempts: number // nº de runs da fase atual (tentativas) — sufixo "(2ª tentativa)"
  phaseCount: number // total de runs/fases na issue
  tokens: number
  costUsd: number
  live: boolean // alguma sessão viva
  needsYou: boolean // alguma aprovação/pergunta pendente nesta issue
  updatedAt: string // última atividade (max updated_at dos runs)
  childrenTotal?: number // épico: nº de filhos
  childrenClosed?: number // épico: filhos fechados
  epicNumber?: number // filha: número do épico-pai (p/ agrupar a lista sob o épico)
}

// runs cujo `issue_id` é na verdade um PR: `review` e `correct` operam SOBRE um PR aberto, não sobre
// uma issue — a UI rotula "PR #N" (não "issue #N") p/ não se passar por issue. #455
export const isPrRun = (agent: string): boolean => agent === 'review' || agent === 'correct'

// limpa prefixos de rótulo do título cru da issue (ex.: "[needs-human] ...").
function cleanTitle(t: string | undefined | null): string {
  return (t ?? '').replace(/^\[needs-human\]\s*/, '').trim()
}

// Resolve o título da conversa SEM nunca cair em "#N" cru (incômodo real: run de issue fechada/PR
// não está no /issues/tree — só as ABERTAS — então sumia o nome). Cadeia: título do tree → último
// título conhecido (cache acumulado de todo tree.nodes, ver use-conversations) → "Conversa #N".
function resolveTitle(issueId: string, treeTitle: string | undefined, titleCache?: Map<string, string>): string {
  const fromTree = cleanTitle(treeTitle)
  if (fromTree) return fromTree
  const cached = titleCache?.get(issueId)
  if (cached) return cached
  return `Conversa #${issueId}`
}

const PHASE_ORDER = ['queued', 'running', 'verifying', 'waiting', 'failed', 'abandoned', 'done']

// quem "precisa de você / ao vivo" vem primeiro; depois por última atividade (inbox).
function attentionRank(c: Conversation): number {
  if (c.needsYou) return 0
  if (c.live) return 1
  return 2
}

export function groupConversations(
  runs: Execution[],
  tree: IssueGraph | null,
  costByRun: Record<number, { tokens: number; cost_usd: number }>,
  pendingExecIds: Set<number>,
  titleCache?: Map<string, string>,
): Conversation[] {
  const nodes = new Map((tree?.nodes ?? []).map((n) => [String(n.number), n]))
  // filhos de cada épico (arestas de hierarquia) + o mapa inverso filha→épico (p/ agrupar a lista).
  const kidsOf = new Map<string, number[]>()
  const epicOf = new Map<string, number>()
  for (const e of tree?.edges ?? []) {
    if (e.kind === 'epic-child' || e.kind === 'subissue-native') {
      const k = String(e.from)
      kidsOf.set(k, [...(kidsOf.get(k) ?? []), e.to])
      epicOf.set(String(e.to), e.from) // última aresta vence (dedup já garante 1 pai estrutural)
    }
  }

  // agrupa runs pela issue EFETIVA: runs review/correct têm issue_id = nº do PR, mas o backend
  // resolve `parent_issue` (a issue de quem abriu o PR) → caem na conversa da issue-mãe, não num
  // "#PR" solto. Sem parent_issue (run normal, ou mãe fora da página) → agrupa pelo próprio id. #455
  const byIssue = new Map<string, Execution[]>()
  for (const r of runs) {
    const key = r.parent_issue ?? r.issue_id
    byIssue.set(key, [...(byIssue.get(key) ?? []), r])
  }

  const convs: Conversation[] = []
  for (const [issueId, group] of byIssue) {
    const sorted = [...group].sort((a, b) => a.created_at.localeCompare(b.created_at))
    const latest = sorted[sorted.length - 1]
    const node = nodes.get(issueId)
    const isEpic = !!node?.is_epic
    const attempts = sorted.filter((r) => r.agent === latest.agent).length
    const kids = kidsOf.get(issueId)
    convs.push({
      issueId,
      title: resolveTitle(issueId, node?.title, titleCache),
      isEpic,
      ...(epicOf.has(issueId) ? { epicNumber: epicOf.get(issueId) } : {}),
      latestRunId: latest.id,
      phaseAgent: latest.agent,
      phaseState: latest.state,
      attempts,
      phaseCount: sorted.length,
      tokens: sorted.reduce((s, r) => s + (costByRun[r.id]?.tokens ?? 0), 0),
      costUsd: sorted.reduce((s, r) => s + (costByRun[r.id]?.cost_usd ?? 0), 0),
      live: sorted.some((r) => !!r.live),
      needsYou: sorted.some((r) => pendingExecIds.has(r.id)),
      updatedAt: sorted.reduce((m, r) => (r.updated_at > m ? r.updated_at : m), ''),
      ...(isEpic && kids
        ? {
            childrenTotal: kids.length,
            childrenClosed: kids.filter((n) => nodes.get(String(n))?.state === 'closed').length,
          }
        : {}),
    })
  }

  // filhas de épico ABERTAS no tree mas ainda SEM run → entram como conversa "sem atividade", p/
  // aparecerem aninhadas sob o épico (senão o contador diz "0/4" e só a filha com run aparece).
  // Clicar abre o refino da issue (latestRunId=0 + !isEpic → onOpenIssue no rail).
  for (const [childId, epicNum] of epicOf) {
    if (byIssue.has(childId)) continue // já tem run → já virou conversa acima
    const node = nodes.get(childId)
    if (!node || node.is_epic) continue // fora do tree (fechada) ou é épico → pula
    if (!nodes.get(String(epicNum))?.is_epic) continue // pai não é épico conhecido
    convs.push({
      issueId: childId,
      title: resolveTitle(childId, node.title, titleCache),
      isEpic: false,
      epicNumber: epicNum,
      latestRunId: 0, // sem run → clicar abre o refino da issue
      phaseAgent: '',
      phaseState: '',
      attempts: 0,
      phaseCount: 0,
      tokens: 0,
      costUsd: 0,
      live: false,
      needsYou: false,
      updatedAt: '',
    })
  }

  // épicos do tree COM filhos mas SEM run próprio ainda entram como conversa (card de épico)
  for (const [epicId, kids] of kidsOf) {
    if (byIssue.has(epicId)) continue
    const node = nodes.get(epicId)
    if (!node?.is_epic) continue
    convs.push({
      issueId: epicId,
      title: resolveTitle(epicId, node.title, titleCache),
      isEpic: true,
      latestRunId: 0, // sem run próprio → abre a épico-thread
      phaseAgent: '',
      phaseState: '',
      attempts: 0,
      phaseCount: 0,
      tokens: 0,
      costUsd: 0,
      live: false,
      needsYou: false,
      updatedAt: '',
      childrenTotal: kids.length,
      childrenClosed: kids.filter((n) => nodes.get(String(n))?.state === 'closed').length,
    })
  }

  return convs.sort(
    (a, b) =>
      attentionRank(a) - attentionRank(b) || b.updatedAt.localeCompare(a.updatedAt),
  )
}

// bucket (filtro de estado) da conversa = estado da fase atual (não "algum run já falhou")
export function convBucket(c: Conversation): 'ativos' | 'fila' | 'done' | 'falhas' {
  if (c.live || c.phaseState === 'running' || c.phaseState === 'verifying' || c.phaseState === 'waiting')
    return 'ativos'
  if (c.phaseState === 'queued') return 'fila'
  if (c.phaseState === 'failed' || c.phaseState === 'abandoned') return 'falhas'
  return 'done'
}

export { PHASE_ORDER }
