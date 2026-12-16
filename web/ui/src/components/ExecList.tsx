import { useCallback, useEffect, useMemo, useState } from 'react'
import { listExecutions } from '@/lib/api'
import type { Execution } from '@/types'
import { isPrRun } from '@/lib/fleet'
import { timeAgo } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Card } from './ui/card'
import { StatePill } from './ui/state-pill'
import { Stat } from './ui/stat'
import { Td, Th } from './ui/table'
import { TableSkeleton } from './ui/skeleton'
import { EmptyState } from './ui/empty-state'
import { ErrorState } from './ui/error-state'

// Buckets de estado (mais útil ao operador que o estado cru): o filtro opera sobre eles.
const BUCKETS: { key: string; label: string; states: string[] }[] = [
  { key: 'todos', label: 'Todos', states: [] },
  { key: 'ativos', label: 'Ativos', states: ['running', 'waiting', 'verifying'] },
  { key: 'fila', label: 'Na fila', states: ['queued'] },
  { key: 'done', label: 'Concluídos', states: ['done'] },
  { key: 'falhas', label: 'Falhas', states: ['failed', 'abandoned'] },
]

const PAGE = 100 // tamanho da página ("carregar mais" soma +100)

// Lista de execuções (torre de controle). Com `auto`, repõe a cada 4s sem recarregar a página.
// Busca por nº da issue OU da execução (server-side, acha em TODOS os runs) + paginação + filtro.
export function ExecList({ auto, onSelect }: { auto: boolean; onSelect: (id: number) => void }) {
  const [rows, setRows] = useState<Execution[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [bucket, setBucket] = useState('todos')
  const [q, setQ] = useState('') // busca por nº da issue OU da execução (server-side)
  // `shown` = quantos runs a tela mostra (cresce com "carregar mais"). O load SEMPRE busca `shown`
  // a partir do offset 0 → o auto-refresh preserva a janela expandida (bug: antes voltava p/ 100).
  const [shown, setShown] = useState(PAGE)
  const [hasMore, setHasMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)

  const load = useCallback(async () => {
    try {
      const d = await listExecutions({ limit: shown, offset: 0, q: q.trim() || undefined })
      setRows(d.executions)
      setHasMore(d.executions.length === shown) // veio cheio → pode haver mais no servidor
      setError(null)
    } catch {
      setError('Não consegui carregar as execuções. Verifique o token do console.')
    } finally {
      setLoading(false)
    }
  }, [q, shown])

  // "carregar mais" só AUMENTA a janela; o load (via dep de `shown`) refaz a busca já com +100.
  function loadMore() {
    setLoadingMore(true)
    setShown((s) => s + PAGE)
  }
  useEffect(() => {
    setLoadingMore(false)
  }, [rows])

  // trocar a busca volta a janela ao tamanho de 1 página (não herda um "shown" gigante)
  useEffect(() => {
    setShown(PAGE)
  }, [q])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!auto) return
    const t = setInterval(() => void load(), 4000)
    return () => clearInterval(t)
  }, [auto, load])

  // Um run com sessão viva (co-piloto/resolução) fica state="queued", mas é ATIVO de fato — então
  // conta como "Ativos", NÃO como "Na fila" (senão a conversa viva se esconde na fila e engana).
  const inBucket = (r: Execution, b: (typeof BUCKETS)[number]) => {
    if (!b.states.length) return true // "Todos"
    if (b.key === 'ativos') return !!r.live || b.states.includes(r.state)
    if (b.key === 'fila') return b.states.includes(r.state) && !r.live
    return b.states.includes(r.state)
  }

  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const b of BUCKETS) c[b.key] = rows.filter((r) => inBucket(r, b)).length
    return c
  }, [rows])

  const active = BUCKETS.find((b) => b.key === bucket) ?? BUCKETS[0]
  const filtered = rows.filter((r) => inBucket(r, active))

  if (loading) return <TableSkeleton rows={6} cols={5} />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />

  return (
    <div className="space-y-4">
      {/* cards-resumo: número grande, contexto pequeno */}
      <div className="grid grid-cols-3 gap-2 sm:max-w-md" data-testid="exec-summary">
        <Stat label="Ativos" value={counts.ativos} accent={counts.ativos > 0} />
        <Stat label="Concluídos" value={counts.done} />
        <Stat label="Falhas" value={counts.falhas} />
      </div>

      {/* busca por nº da issue OU execução (server-side) + filtro por estado (chips) */}
      <div className="flex flex-wrap items-center gap-2" data-testid="exec-filters">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value.replace(/[^0-9]/g, ''))}
          inputMode="numeric"
          placeholder="buscar nº (issue ou exec)…"
          aria-label="buscar execuções por número da issue ou da execução"
          className="w-44 rounded-lg border border-border bg-background px-2.5 py-1 text-xs outline-none focus:border-accent"
        />
        {q && (
          <button
            onClick={() => setQ('')}
            aria-label="limpar busca"
            className="rounded-full border border-border px-2 py-1 text-xs text-muted hover:border-accent"
          >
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
              bucket === b.key
                ? 'border-accent bg-accent/10 text-accent'
                : 'border-border text-muted hover:border-accent',
            )}
          >
            {b.label} <span className="tabular-nums opacity-70">{counts[b.key]}</span>
          </button>
        ))}
      </div>

      {!rows.length ? (
        <EmptyState
          icon="⚡"
          title={q ? `Nada encontrado para "${q}"` : 'Nenhuma execução ainda'}
          hint={
            q
              ? 'Busca por nº da issue ou da execução. Confira o número ou limpe a busca.'
              : 'Abra uma issue e clique em Refinar ou Implementar — a execução aparece aqui ao vivo.'
          }
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          title={`Nenhuma execução em "${active.label.toLowerCase()}"`}
          hint="Troque o filtro acima."
        />
      ) : (
        <>
          {/* Celular: cards tocáveis (a linha inteira abre o detalhe). */}
          <div className="flex flex-col gap-2 sm:hidden">
            {filtered.map((r) => (
              <button
                key={r.id}
                onClick={() => onSelect(r.id)}
                className="rounded-xl border border-border bg-surface p-3 text-left hover:border-accent"
              >
                <div className="flex items-center justify-between gap-2">
                  <StatePill state={r.state} live={r.live} />
                  <span className="text-xs text-muted">{timeAgo(r.updated_at)}</span>
                </div>
                <div className="mt-1.5 text-sm">
                  <span className="font-medium">{isPrRun(r.agent) ? 'PR ' : ''}#{r.issue_id}</span>{' '}
                  <span className="text-muted">
                    · {r.agent} · exec {r.id}
                  </span>
                </div>
              </button>
            ))}
          </div>

          {/* Tablet/desktop: tabela — estado ANCORA a linha. */}
          <Card className="hidden overflow-hidden p-0 sm:block" data-testid="exec-table">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-muted">
                  <Th>estado</Th>
                  <Th>issue</Th>
                  <Th>agente</Th>
                  <Th>quando</Th>
                  <Th>exec</Th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => (
                  <tr
                    key={r.id}
                    onClick={() => onSelect(r.id)}
                    className="cursor-pointer border-t border-border hover:bg-background/40"
                  >
                    <Td>
                      <StatePill state={r.state} live={r.live} />
                    </Td>
                    <Td>
                      <span className="font-medium">#{r.issue_id}</span>
                    </Td>
                    <Td>{r.agent}</Td>
                    <Td className="text-muted">{timeAgo(r.updated_at)}</Td>
                    <Td mono className="text-muted">
                      {r.id}
                      {r.attempt > 0 ? ` ·t${r.attempt}` : ''}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}

      {/* paginação: só quando a última página veio cheia (pode haver mais no servidor) */}
      {hasMore && rows.length > 0 && (
        <div className="flex justify-center pt-1">
          <button
            onClick={() => void loadMore()}
            disabled={loadingMore}
            className="rounded-full border border-border px-4 py-1.5 text-xs text-muted hover:border-accent disabled:opacity-50"
          >
            {loadingMore ? 'carregando…' : `Carregar mais (${rows.length} carregadas)`}
          </button>
        </div>
      )}
    </div>
  )
}
