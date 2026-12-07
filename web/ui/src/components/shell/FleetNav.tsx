import { useMemo, useState } from 'react'
import { cn } from '@/lib/utils'
import { Icon } from '@/components/ui/icon'
import { useConversations } from '@/lib/use-conversations'
import type { Conversation } from '@/lib/fleet'

// FROTA no RAIL (conversa-frota, #388): "Frota" vira um disclosure expansível no menu — lista de
// conversas (issue→thread), cara de app de chat. 1ª entrada = "Visão geral" (abre o painel/filtros);
// depois as conversas (atenção no topo). Clicar abre a thread na área principal. Reusa o hook único.

const PHASE_LABEL: Record<string, string> = {
  refine: 'refino', impl: 'impl', review: 'review', correct: 'correção', resolve: 'resolução',
}
function phaseDot(state: string, live: boolean): string {
  if (live) return 'bg-success'
  if (state === 'done') return 'bg-success'
  if (state === 'failed' || state === 'abandoned') return 'bg-destructive'
  if (state === 'running' || state === 'verifying') return 'bg-info'
  if (state === 'waiting' || state === 'queued') return 'bg-warning'
  return 'bg-muted'
}
const stateWord = (s: string): string =>
  ({ done: 'concluído', failed: 'falhou', abandoned: 'abandonado', running: 'rodando',
     verifying: 'verificando', waiting: 'aguarda você', queued: 'na fila' } as Record<string, string>)[s] ?? s

export function FleetNav({
  execsActive,
  selectedRun,
  auto,
  onOpenOverview,
  onOpenConversation,
  onOpenEpic,
}: {
  execsActive: boolean // view === 'execs' (a Frota é a view ativa)
  selectedRun: number | null // run aberto na thread (null = painel "Visão geral")
  auto: boolean
  onOpenOverview: () => void
  onOpenConversation: (runId: number) => void
  onOpenEpic: (n: number) => void
}) {
  const [open, setOpen] = useState<boolean>(() => localStorage.getItem('frota.open') !== '0')
  const [q, setQ] = useState('')
  const { convs } = useConversations(auto)

  function toggle() {
    setOpen((o) => {
      localStorage.setItem('frota.open', o ? '0' : '1')
      return !o
    })
  }

  const overviewActive = execsActive && selectedRun === null
  const filtered = useMemo(() => {
    const list = convs ?? []
    const needle = q.trim()
    if (!needle) return list
    return list.filter((c) => c.issueId === needle || String(c.latestRunId) === needle)
  }, [convs, q])
  const needAttention = filtered.filter((c) => c.needsYou || c.live)
  const rest = filtered.filter((c) => !c.needsYou && !c.live)
  const openConv = (c: Conversation) =>
    c.isEpic && c.latestRunId === 0 ? onOpenEpic(Number(c.issueId)) : onOpenConversation(c.latestRunId)

  return (
    <div className="flex min-h-0 flex-col">
      {/* disclosure "Frota" */}
      <button
        onClick={toggle}
        aria-expanded={open}
        aria-controls="frota-section"
        data-testid="frota-disclosure"
        className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-muted transition-colors hover:bg-background/50 hover:text-foreground"
      >
        <Icon name="execs" />
        <span className="flex-1 text-left font-medium">Frota</span>
        <Icon
          name="chevron"
          className={cn('h-4 w-4 transition-transform', open ? 'rotate-90' : '')}
        />
      </button>

      {open && (
        <div id="frota-section" className="ml-4 flex min-h-0 flex-col border-l border-border pl-2">
          {/* 1ª entrada: Visão geral (abre o painel/filtros) — distinta das conversas */}
          <div className="relative">
            {overviewActive && (
              <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />
            )}
            <button
              onClick={onOpenOverview}
              aria-current={overviewActive ? 'page' : undefined}
              data-testid="frota-overview"
              className={cn(
                'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm transition-colors',
                overviewActive ? 'bg-background font-medium text-foreground' : 'text-muted hover:bg-background/50 hover:text-foreground',
              )}
            >
              <Icon name="panel" className="h-4 w-4 shrink-0" />
              <span className="flex-1">Visão geral da frota</span>
            </button>
          </div>

          {/* busca fina (os filtros ricos por fase/bucket moram no painel "Visão geral") */}
          <div className="relative my-1">
            <input
              value={q}
              onChange={(e) => setQ(e.target.value.replace(/[^0-9]/g, ''))}
              inputMode="numeric"
              placeholder="buscar nº…"
              aria-label="buscar conversa por número da issue ou da execução"
              className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
            />
          </div>

          {/* lista rolável — não empurra Inbox/Mapa/Config pra fora (max-h + overflow) */}
          <div className="flex max-h-[42vh] min-h-0 flex-col gap-0.5 overflow-y-auto pr-0.5">
            {convs === null ? (
              <p className="px-2 py-2 text-xs text-muted">carregando…</p>
            ) : filtered.length === 0 ? (
              <p className="px-2 py-2 text-xs text-muted">{q ? `nada p/ "${q}"` : 'nenhuma conversa'}</p>
            ) : (
              <>
                {needAttention.map((c) => (
                  <ConvItem key={c.issueId} c={c} active={selectedRun === c.latestRunId && execsActive} onOpen={() => openConv(c)} />
                ))}
                {rest.map((c) => (
                  <ConvItem key={c.issueId} c={c} active={selectedRun === c.latestRunId && execsActive} onOpen={() => openConv(c)} />
                ))}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function ConvItem({ c, active, onOpen }: { c: Conversation; active: boolean; onOpen: () => void }) {
  const phase = PHASE_LABEL[c.phaseAgent] ?? c.phaseAgent
  return (
    <div className="relative">
      {active && <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />}
      <button
        onClick={onOpen}
        aria-current={active ? 'page' : undefined}
        data-testid={`frota-conv-${c.issueId}`}
        className={cn(
          'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors active:scale-[0.99]',
          active ? 'bg-accent/10 text-foreground' : 'hover:bg-background/50',
        )}
      >
        {/* dot de fase (cor) + a fase em texto na linha 2: status NUNCA só por cor */}
        <span
          className={cn('mt-1 size-2 shrink-0 rounded-full', c.isEpic ? 'bg-accent' : phaseDot(c.phaseState, c.live))}
          aria-hidden
        />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] leading-tight">{c.title || `issue ${c.issueId}`}</span>
          <span className="block truncate text-[11px] leading-tight text-muted">
            #{c.issueId} · {c.isEpic ? 'épico' : `${phase} · ${stateWord(c.phaseState)}`}
          </span>
        </span>
        {/* indicador compacto de atenção: texto no aria-label (não só cor) */}
        {c.needsYou ? (
          <span
            className="size-2 shrink-0 rounded-full bg-destructive"
            role="img"
            aria-label="precisa de você"
            title="precisa de você"
          />
        ) : c.live ? (
          <span
            className="size-2 shrink-0 animate-pulse rounded-full bg-success"
            role="img"
            aria-label="sessão ao vivo"
            title="ao vivo"
          />
        ) : null}
      </button>
    </div>
  )
}
