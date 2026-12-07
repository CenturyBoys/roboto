import { useState } from 'react'
import { FleetList } from './FleetList'
import { ExecList } from './ExecList'
import { cn } from '@/lib/utils'

// FROTA: a tela principal. Toggle "Por issue" (lista de conversas, default) × "Por run" (a tabela
// crua de execuções individuais — debug, zero perda de dado). O modo persiste por usuário.
type Mode = 'issue' | 'run'

export function FleetView({
  auto,
  onOpenRun,
  onOpenEpic,
}: {
  auto: boolean
  onOpenRun: (runId: number) => void
  onOpenEpic: (n: number) => void
}) {
  const [mode, setMode] = useState<Mode>(() => (localStorage.getItem('fleet.mode') === 'run' ? 'run' : 'issue'))
  function pick(m: Mode) {
    setMode(m)
    localStorage.setItem('fleet.mode', m)
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">Frota</h2>
        <div className="inline-flex rounded-lg border border-border bg-background p-0.5 text-xs" role="tablist" aria-label="modo da frota">
          {(['issue', 'run'] as const).map((m) => (
            <button
              key={m}
              role="tab"
              aria-selected={mode === m}
              onClick={() => pick(m)}
              className={cn(
                'rounded-md px-3 py-1 font-medium transition-colors',
                mode === m ? 'bg-accent text-on-accent' : 'text-muted hover:text-foreground',
              )}
            >
              {m === 'issue' ? 'Por issue' : 'Por run'}
            </button>
          ))}
        </div>
      </div>
      {mode === 'issue' ? (
        <FleetList auto={auto} onOpenRun={onOpenRun} onOpenEpic={onOpenEpic} />
      ) : (
        <ExecList auto={auto} onSelect={onOpenRun} />
      )}
    </div>
  )
}
