import { useEffect, useState } from 'react'
import { getHealth, setAutonomy } from '@/lib/api'
import { AUTONOMY, AUTONOMY_LEVELS, type AutonomyLevel } from '@/lib/autonomy'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Régua de autonomia: 3 níveis com ícone. Troca ao vivo (persiste no app_config). O MERGE é sempre
// humano (D7) em qualquer nível — o nível muda só o que ELE faz sozinho até abrir o PR.
export function AutonomyControl() {
  const [level, setLevel] = useState<AutonomyLevel | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getHealth()
      .then((h) => setLevel(((h.autonomy as AutonomyLevel) ?? 'free') || 'free'))
      .catch(() => setLevel('free'))
  }, [])

  async function pick(next: AutonomyLevel) {
    if (next === level) return
    const prev = level
    setLevel(next)
    setBusy(true)
    try {
      const res = await setAutonomy(next)
      setLevel(res.autonomy as AutonomyLevel)
      toast(`Autonomia: ${AUTONOMY[next].label} ${AUTONOMY[next].icon}`, 'success')
    } catch {
      setLevel(prev)
      toast('Erro ao mudar a autonomia (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Autonomia do fleet</CardTitle>
      <p className="mb-3 text-sm text-muted">
        O quanto ele age sozinho até abrir o PR. O <b>merge é sempre seu</b> (D7) — nenhum nível
        mergeia ou apaga sozinho. O drive continua avançando as outras tarefas enquanto você valida.
      </p>
      <div className="grid grid-cols-3 gap-2">
        {AUTONOMY_LEVELS.map((lvl) => {
          const on = level === lvl
          return (
            <button
              key={lvl}
              type="button"
              disabled={busy}
              onClick={() => void pick(lvl)}
              aria-pressed={on}
              className={
                'flex flex-col items-center gap-1 rounded-lg border p-3 text-center transition ' +
                (on
                  ? 'border-accent bg-accent/10'
                  : 'border-border hover:border-border/70 hover:bg-background/60') +
                (busy ? ' opacity-60' : '')
              }
            >
              <span className="text-2xl leading-none">{AUTONOMY[lvl].icon}</span>
              <span className={'text-sm font-medium ' + (on ? 'text-accent' : 'text-foreground')}>
                {AUTONOMY[lvl].label}
              </span>
              <span className="text-[11px] text-muted">{AUTONOMY[lvl].hint}</span>
            </button>
          )
        })}
      </div>
      {level === null && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
  )
}
