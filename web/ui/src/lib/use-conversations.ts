import { useCallback, useEffect, useState } from 'react'
import { getCosts, getIssueTree, listExecutions, listInteractions } from '@/lib/api'
import type { Execution, IssueGraph } from '@/types'
import { groupConversations, type Conversation } from '@/lib/fleet'

// Hook ÚNICO da frota (conversa-frota): busca /executions + /issues/tree + /costs + /interactions e
// devolve as CONVERSAS agrupadas por issue. Chamado 1x no AppShell e passado às duas instâncias do
// Sidebar (rail + gaveta) — sem duplicar o fetch.
//
// STALE-WHILE-REVALIDATE (#389): "a vista inicial já existe". Ao montar, o estado JÁ vem do último
// snapshot conhecido (cache de módulo → localStorage) e a revalidação roda por baixo. Skeleton só
// aparece no 1º uso REAL (nada em cache). Trocar de view ou RECARREGAR a página não volta pro vazio.
// `auto` liga o poll de revalidação (4s).

const LS_KEY = 'frota.convs.v1'

// cache de MÓDULO (singleton): sobrevive a troca de view/remount do componente dentro da sessão.
let _memCache: Conversation[] | null = null

function loadPersisted(): Conversation[] | null {
  if (_memCache !== null) return _memCache
  try {
    const raw = localStorage.getItem(LS_KEY)
    if (raw) _memCache = JSON.parse(raw) as Conversation[]
  } catch {
    /* localStorage indisponível / JSON corrompido: ignora, começa do zero */
  }
  return _memCache
}

function persist(convs: Conversation[]): void {
  _memCache = convs
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(convs))
  } catch {
    /* quota/indisponível: o cache de módulo ainda serve a sessão */
  }
}

// só p/ testes: zera o cache de módulo entre casos (o singleton sobreviveria e vazaria o snapshot).
export function _resetConversationsCache(): void {
  _memCache = null
}

export function useConversations(auto: boolean): {
  convs: Conversation[] | null
  error: string | null
  reload: () => void
} {
  // 1º paint já com o último snapshot (cache/localStorage) — null só no 1º uso de verdade.
  const [convs, setConvs] = useState<Conversation[] | null>(() => loadPersisted())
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
      const next = groupConversations(ex.executions as Execution[], tree, costByRun, pending)
      setConvs(next)
      persist(next) // atualiza o snapshot p/ o próximo mount/reload pintar na hora
      setError(null)
    } catch {
      setError('Não consegui carregar a frota. Verifique o token do console.')
    }
  }, [])

  useEffect(() => {
    void load() // revalida SEMPRE ao montar (mesmo com cache pintado) — stale-while-revalidate
  }, [load])
  useEffect(() => {
    if (!auto) return
    const t = setInterval(() => void load(), 4000)
    return () => clearInterval(t)
  }, [auto, load])

  return { convs, error, reload: () => void load() }
}
