import { useCallback, useEffect, useState } from 'react'
import { getCosts, getIssueTree, listExecutions, listInteractions } from '@/lib/api'
import type { Execution, IssueGraph } from '@/types'
import { groupConversations, type Conversation } from '@/lib/fleet'

// Hook ÚNICO da frota (conversa-frota): busca /executions + /issues/tree + /costs + /interactions e
// devolve as CONVERSAS agrupadas por issue. Extraído do FleetList p/ ser reaproveitado tanto pela
// lista no rail (FleetNav) quanto pelo painel "Visão geral" (FleetList) — sem duplicar o fetch.
// `auto` liga o poll de 4s. Devolve também `error` e `reload` p/ retry.
export function useConversations(auto: boolean): {
  convs: Conversation[] | null
  error: string | null
  reload: () => void
} {
  const [convs, setConvs] = useState<Conversation[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [ex, tree, costs, inter] = await Promise.all([
        listExecutions({ limit: 200 }),
        getIssueTree().catch(() => null as IssueGraph | null),
        getCosts().catch(() => null),
        listInteractions().catch(() => ({ interactions: [] })),
      ])
      const costByRun: Record<number, { tokens: number; cost_usd: number }> = {}
      for (const r of costs?.by_execution ?? []) costByRun[r.run_id] = { tokens: r.tokens, cost_usd: r.cost_usd }
      const pending = new Set(
        (inter.interactions ?? []).filter((i) => i.status === 'pending').map((i) => i.execution_id),
      )
      setConvs(groupConversations(ex.executions as Execution[], tree, costByRun, pending))
      setError(null)
    } catch {
      setError('Não consegui carregar a frota. Verifique o token do console.')
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    if (!auto) return
    const t = setInterval(() => void load(), 4000)
    return () => clearInterval(t)
  }, [auto, load])

  return { convs, error, reload: () => void load() }
}
