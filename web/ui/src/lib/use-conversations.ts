import { useCallback, useEffect, useState } from 'react'
import { getCosts, getIssueTitles, getIssueTree, listExecutions, listInteractions } from '@/lib/api'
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
const LS_TITLES = 'frota.titles.v1'

// cache de MÓDULO (singleton): sobrevive a troca de view/remount do componente dentro da sessão.
let _memCache: Conversation[] | null = null

// Cache ACUMULADO de títulos por issueId (issueId→título). O /issues/tree só traz issues ABERTAS,
// então quando um run é de issue FECHADA/PR o título sumia e a lista mostrava "#N" cru. Aqui guardamos
// o último título conhecido de CADA nó que já passou pelo tree → a conversa mantém o nome depois de
// fechar. Persiste em localStorage p/ sobreviver a reload. (Fatia 1 da reforma da Frota.)
let _titleCache: Record<string, string> | null = null

function loadTitles(): Record<string, string> {
  if (_titleCache !== null) return _titleCache
  try {
    const raw = localStorage.getItem(LS_TITLES)
    _titleCache = raw ? (JSON.parse(raw) as Record<string, string>) : {}
  } catch {
    _titleCache = {}
  }
  return _titleCache
}

function rememberTitles(tree: IssueGraph | null): Map<string, string> {
  const cache = loadTitles()
  let changed = false
  for (const n of tree?.nodes ?? []) {
    const t = (n.title ?? '').replace(/^\[needs-human\]\s*/, '').trim()
    if (t && cache[String(n.number)] !== t) {
      cache[String(n.number)] = t
      changed = true
    }
  }
  if (changed) {
    try {
      localStorage.setItem(LS_TITLES, JSON.stringify(cache))
    } catch {
      /* quota/indisponível: o cache de módulo ainda serve a sessão */
    }
  }
  return new Map(Object.entries(cache))
}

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

// issueIds cujo título já tentamos buscar nesta sessão (acharam ou não) — não re-busca em loop.
const _titleTried = new Set<string>()

// grava no cache (localStorage) os títulos buscados das issues FECHADAS (fora do tree).
function addTitles(fetched: Record<string, string>): boolean {
  const cache = loadTitles()
  let changed = false
  for (const [id, t] of Object.entries(fetched)) {
    const clean = (t ?? '').replace(/^\[needs-human\]\s*/, '').trim()
    if (clean && cache[id] !== clean) {
      cache[id] = clean
      changed = true
    }
  }
  if (changed) {
    try {
      localStorage.setItem(LS_TITLES, JSON.stringify(cache))
    } catch {
      /* quota/indisponível: o cache de módulo ainda serve a sessão */
    }
  }
  return changed
}

// só p/ testes: zera o cache de módulo entre casos (o singleton sobreviveria e vazaria o snapshot).
export function _resetConversationsCache(): void {
  _memCache = null
  _titleCache = null
  _titleTried.clear()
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
      const titles = rememberTitles(tree) // acumula/relê o cache de títulos (Fatia 1)
      const next = groupConversations(ex.executions as Execution[], tree, costByRun, pending, titles)
      setConvs(next)
      persist(next) // atualiza o snapshot p/ o próximo mount/reload pintar na hora
      setError(null)

      // títulos de issues FECHADAS (fora do tree): busca os que faltam (1x por id/sessão) e re-agrupa.
      const missing = [
        ...new Set(next.filter((c) => !titles.has(c.issueId)).map((c) => c.issueId)),
      ].filter((id) => /^\d+$/.test(id) && !_titleTried.has(id))
      if (missing.length) {
        missing.forEach((id) => _titleTried.add(id))
        const fetched = await getIssueTitles(missing.slice(0, 40).map(Number)).catch(() => null)
        if (fetched && addTitles(fetched.titles)) {
          const titles2 = new Map(Object.entries(loadTitles()))
          const next2 = groupConversations(ex.executions as Execution[], tree, costByRun, pending, titles2)
          setConvs(next2)
          persist(next2)
        }
      }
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
