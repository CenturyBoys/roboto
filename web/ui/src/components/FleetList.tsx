import { useCallback, useEffect, useMemo, useState } from 'react'
import { getCosts, getIssueTree, listExecutions, listInteractions } from '@/lib/api'
import type { Execution, IssueGraph } from '@/types'
import { groupConversations, convBucket, type Conversation } from '@/lib/fleet'
import { timeAgo } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Stat } from './ui/stat'
import { TableSkeleton } from './ui/skeleton'
import { EmptyState } from './ui/empty-state'
import { ErrorState } from './ui/error-state'

// FROTA — lista de CONVERSAS (uma por issue/épico, agrupando os runs). Clicar abre a thread contínua
// da issue (ou a épico-thread). Status = fase atual. Reusa /executions + /issues/tree + /costs +
// /interactions (zero endpoint novo).

const BUCKETS = [
  { key: 'todos', label: 'Todas' },
  { key: 'ativos', label: 'Ativas' },
  { key: 'fila', label: 'Na fila' },
  { key: 'done', label: 'Concluídas' },
  { key: 'falhas', label: 'Falhas' },
] as const

const PHASE_LABEL: Record<string, string> = {
  refine: 'refino',
  impl: 'impl',
  review: 'review',
  correct: 'correção',
  resolve: 'resolução',
}
function phaseDot(state: string, live: boolean): string {
  if (live) return 'bg-success'
  if (state === 'done') return 'bg-success'
  if (state === 'failed' || state === 'abandoned') return 'bg-destructive'
  if (state === 'running' || state === 'verifying') return 'bg-info'
  if (state === 'waiting' || state === 'queued') return 'bg-warning'
  return 'bg-muted'
}
const ord = (n: number) => `${n}ª`

export function FleetList({
  auto,
  onOpenRun,
  onOpenEpic,
}: {
  auto: boolean
  onOpenRun: (runId: number) => void
  onOpenEpic: (n: number) => void
}) {
  const [convs, setConvs] = useState<Conversation[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [bucket, setBucket] = useState('todos')
  const [q, setQ] = useState('')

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
      const pending = new Set((inter.interactions ?? []).filter((i) => i.status === 'pending').map((i) => i.execution_id))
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

  const counts = useMemo(() => {
    const c: Record<string, number> = { todos: convs?.length ?? 0 }
    for (const b of BUCKETS) if (b.key !== 'todos') c[b.key] = (convs ?? []).filter((x) => convBucket(x) === b.key).length
    return c
  }, [convs])

  const filtered = useMemo(() => {
    let list = convs ?? []
    if (bucket !== 'todos') list = list.filter((c) => convBucket(c) === bucket)
    const needle = q.trim()
    if (needle) list = list.filter((c) => c.issueId === needle || String(c.latestRunId) === needle)
    return list
  }, [convs, bucket, q])

  const needAttention = filtered.filter((c) => c.needsYou || c.live)
  const rest = filtered.filter((c) => !c.needsYou && !c.live)

  if (convs === null && !error) return <TableSkeleton rows={6} cols={3} />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />

  const open = (c: Conversation) => (c.isEpic && c.latestRunId === 0 ? onOpenEpic(Number(c.issueId)) : onOpenRun(c.latestRunId))

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-3 gap-2 sm:max-w-md">
        <Stat label="Ativas" value={counts.ativos} accent={counts.ativos > 0} />
        <Stat label="Concluídas" value={counts.done} />
        <Stat label="Falhas" value={counts.falhas} />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value.replace(/[^0-9]/g, ''))}
          inputMode="numeric"
          placeholder="buscar nº (issue ou run)…"
          aria-label="buscar na frota por número da issue ou da execução"
          className="w-44 rounded-lg border border-border bg-background px-2.5 py-1 text-xs outline-none focus:border-accent"
        />
        {q && (
          <button onClick={() => setQ('')} aria-label="limpar busca" className="rounded-full border border-border px-2 py-1 text-xs text-muted hover:border-accent">
            limpar ✕
          </button>
        )}
        <span className="text-border">·</span>
        {BUCKETS.map((b) => (
          <button
            key={b.key}
            onClick={() => setBucket(b.key)}
            className={cn(
              'rounded-full border px-3 py-1 text-xs transition-colors',
              bucket === b.key ? 'border-accent bg-accent/10 text-accent' : 'border-border text-muted hover:border-accent',
            )}
          >
            {b.label} <span className="tabular-nums opacity-70">{counts[b.key]}</span>
          </button>
        ))}
      </div>

      {filtered.length === 0 ? (
        <EmptyState icon="⚡" title={q ? `Nada para "${q}"` : 'Nenhuma conversa ainda'} hint="Abra uma issue e refine/implemente — a conversa aparece aqui." />
      ) : (
        <div className="flex flex-col gap-3">
          {needAttention.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <span className="px-1 text-[11px] font-medium uppercase tracking-wide text-muted">Precisa de você · Ao vivo</span>
              {needAttention.map((c) => (
                <ConvRow key={c.issueId} c={c} onOpen={() => open(c)} />
              ))}
            </div>
          )}
          <div className="flex flex-col gap-1.5">
            {rest.map((c) => (
              <ConvRow key={c.issueId} c={c} onOpen={() => open(c)} />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function ConvRow({ c, onOpen }: { c: Conversation; onOpen: () => void }) {
  const phase = PHASE_LABEL[c.phaseAgent] ?? c.phaseAgent
  const stateWord =
    c.phaseState === 'done' ? 'concluído' : c.phaseState === 'failed' ? 'falhou' : c.phaseState === 'abandoned' ? 'abandonado' : c.phaseState === 'running' ? 'rodando' : c.phaseState === 'verifying' ? 'verificando' : c.phaseState === 'waiting' ? 'aguarda você' : c.phaseState === 'queued' ? 'na fila' : c.phaseState
  return (
    <button
      onClick={onOpen}
      className={cn(
        'flex w-full items-center gap-3 rounded-xl border bg-background/30 px-3 py-2.5 text-left transition-colors hover:border-accent',
        c.isEpic ? 'border-accent/40' : 'border-border',
      )}
    >
      {c.isEpic ? (
        <span className="text-base leading-none" aria-hidden>📦</span>
      ) : (
        <span className={cn('inline-block size-2.5 shrink-0 rounded-full', phaseDot(c.phaseState, c.live))} />
      )}
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="shrink-0 font-mono text-sm font-semibold text-accent">#{c.issueId}</span>
          <span className="truncate text-sm">{c.title}</span>
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11px] text-muted">
          {c.isEpic ? (
            <span>
              {c.childrenClosed ?? 0}/{c.childrenTotal ?? 0} filhos{c.phaseCount > 0 ? ` · ${c.phaseCount} fase(s)` : ' · épico'}
            </span>
          ) : (
            <>
              <span className="text-foreground">{phase} · {stateWord}</span>
              {c.attempts > 1 && <span>({ord(c.attempts)} tentativa)</span>}
              {c.phaseCount > 1 && <span>· {c.phaseCount} fases</span>}
              {c.costUsd > 0 && <span className="font-mono">· ${c.costUsd.toFixed(3)}</span>}
            </>
          )}
        </div>
      </div>
      {c.needsYou && <span className="shrink-0 rounded-full bg-warning/20 px-2 py-0.5 text-[10px] font-medium text-warning">precisa de você</span>}
      {c.live && !c.needsYou && <span className="shrink-0 rounded-full bg-success/20 px-2 py-0.5 text-[10px] font-medium text-success">● ao vivo</span>}
      {c.updatedAt && <span className="shrink-0 text-[11px] text-muted">{timeAgo(c.updatedAt)}</span>}
    </button>
  )
}
