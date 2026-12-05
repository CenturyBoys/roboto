import { useEffect, useState } from 'react'
import { listExecutions } from '@/lib/api'
import type { Execution } from '@/types'

// Tira de CAPÍTULOS (conversa-frota, fatia 5): os runs irmãos da MESMA issue (refino → impl →
// review) como fases de UMA conversa. Dá a sensação de "thread por issue" sem backend novo —
// clicar troca de run. Só aparece quando a issue tem mais de um run.
const PHASE: Record<string, string> = { refine: 'Refino', impl: 'Implementação', correct: 'Correção' }
const phaseLabel = (agent: string) => PHASE[agent] ?? agent

function dot(state: string, live: boolean): string {
  if (live) return 'bg-success'
  if (state === 'done') return 'bg-success'
  if (state === 'failed' || state === 'abandoned') return 'bg-destructive'
  if (state === 'running' || state === 'verifying') return 'bg-info'
  return 'bg-muted'
}

export function ExecChapters({
  issueId,
  currentId,
  onOpenRun,
  jumpToPhase = false,
}: {
  issueId: string
  currentId: number
  onOpenRun: (id: number) => void
  // thread contínua (fatia 7): clicar ROLA pra fase na mesma conversa (âncora #phase-<id>) em vez
  // de trocar de tela. Fallback (sem o feed contínuo): abre o run.
  jumpToPhase?: boolean
}) {
  const [runs, setRuns] = useState<Execution[]>([])

  useEffect(() => {
    let alive = true
    if (!issueId) return
    listExecutions({ q: issueId, limit: 50 })
      .then((d) => {
        // só os runs DESTA issue (q casa issue OU exec id; filtra p/ garantir), em ordem cronológica
        if (alive) setRuns(d.executions.filter((r) => r.issue_id === issueId).reverse())
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [issueId])

  if (runs.length < 2) return null // 1 run só → não há "capítulos"

  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="exec-chapters" aria-label="fases da issue">
      {runs.map((r, i) => {
        const on = r.id === currentId
        const go = () => {
          if (jumpToPhase) {
            document.getElementById(`phase-${r.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
          } else if (!on) {
            onOpenRun(r.id)
          }
        }
        return (
          <span key={r.id} className="flex items-center">
            {i > 0 && <span className="px-1 text-border">—</span>}
            <button
              onClick={go}
              aria-current={on ? 'true' : undefined}
              className={
                'flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors ' +
                (on ? 'border-accent bg-accent/10 text-accent' : 'border-border text-muted hover:border-accent')
              }
            >
              <span className={'inline-block size-1.5 rounded-full ' + dot(r.state, !!r.live)} />
              {phaseLabel(r.agent)}
            </button>
          </span>
        )
      })}
    </div>
  )
}
