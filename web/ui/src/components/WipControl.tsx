import { useEffect, useState } from 'react'
import { getHealth, setWip } from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { Icon, type IconName } from './ui/icon'
import { useToast } from './ui/toast'

// Paralelismo (WIP, trilha J): quantos runs rodam EM PARALELO. 0 = sem limite; 1 = sequencial (um
// por vez); N = no máx N concorrentes. Apresentado VISUALMENTE (ícones) p/ quem configura entender
// de cara o que é sequencial × paralelo. O valor vale 100% no PRÓXIMO restart (laço lê no boot) —
// a UI avisa, mas sempre PERSISTE (app_config + env), como a autonomia.

type Preset = { value: number; icon: IconName; label: string; hint: string }

// Os 3 presets canônicos (o que importa é o CONCEITO; o N exato vai no campo custom).
const PRESETS: Preset[] = [
  { value: 1, icon: 'sequential', label: 'Sequencial', hint: 'Um run por vez — mais seguro, sem colisão, mais lento' },
  { value: 2, icon: 'parallel', label: 'Paralelo', hint: 'Alguns runs ao mesmo tempo (2–4) — equilíbrio' },
  { value: 0, icon: 'infinity', label: 'Sem limite', hint: 'Todos que puderem — mais rápido, maior risco de contenção' },
]

// Qual preset destacar p/ o valor atual: 1→Sequencial, 0→Sem limite, >=2→Paralelo.
function presetFor(n: number): number {
  if (n <= 0) return 0
  if (n === 1) return 1
  return 2
}

export function WipControl() {
  const [limit, setLimit] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [custom, setCustom] = useState('')
  const toast = useToast()

  useEffect(() => {
    getHealth()
      .then((h) => setLimit(typeof h.wip_limit === 'number' ? h.wip_limit : 0))
      .catch(() => setLimit(0))
  }, [])

  async function apply(next: number) {
    if (next < 0 || next === limit) return
    const prev = limit
    setLimit(next)
    setBusy(true)
    try {
      const res = await setWip(next)
      setLimit(res.wip_limit)
      setCustom('')
      const how =
        res.wip_limit === 0
          ? 'sem limite'
          : res.wip_limit === 1
            ? 'sequencial (1 por vez)'
            : `até ${res.wip_limit} em paralelo`
      toast(`Paralelismo: ${how}`, 'success')
    } catch {
      setLimit(prev)
      toast('Erro ao mudar o paralelismo (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  const active = limit === null ? null : presetFor(limit)

  return (
    <Card>
      <CardTitle>Paralelismo (WIP)</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Quantos runs rodam <b>ao mesmo tempo</b>. <b>1</b> = um por vez (seguro); <b>2–4</b> = alguns
        em paralelo; <b>0</b> = sem limite (mais rápido, mais contenção).
      </p>
      <div className="grid grid-cols-3 gap-2">
        {PRESETS.map((p) => {
          const on = active === p.value
          return (
            <button
              key={p.value}
              type="button"
              disabled={busy}
              onClick={() => void apply(p.value)}
              aria-pressed={on}
              className={
                'flex flex-col items-center gap-1 rounded-lg border p-3 text-center transition ' +
                (on
                  ? 'border-accent bg-accent/10'
                  : 'border-border hover:border-border/70 hover:bg-background/60') +
                (busy ? ' opacity-60' : '')
              }
            >
              <Icon name={p.icon} className={'h-6 w-6 ' + (on ? 'text-accent' : 'text-foreground')} />
              <span className={'text-sm font-medium ' + (on ? 'text-accent' : 'text-foreground')}>
                {p.label}
              </span>
              <span className="text-[11px] text-muted">{p.hint}</span>
            </button>
          )
        })}
      </div>
      <div className="mt-3 flex items-center gap-2">
        <label htmlFor="wip-custom" className="text-xs text-muted">
          Valor exato (N)
        </label>
        <input
          id="wip-custom"
          type="number"
          min={0}
          inputMode="numeric"
          placeholder={limit === null ? '' : String(limit)}
          value={custom}
          disabled={busy}
          onChange={(e) => setCustom(e.target.value)}
          className="w-20 rounded-md border border-border bg-background px-2 py-1 text-sm"
        />
        <button
          type="button"
          disabled={busy || custom.trim() === '' || Number(custom) < 0 || !Number.isInteger(Number(custom))}
          onClick={() => void apply(Number(custom))}
          className="rounded-md border border-border px-2 py-1 text-sm hover:bg-background/60 disabled:opacity-50"
        >
          Definir
        </button>
      </div>
      <p className="mt-2 text-[11px] text-muted">
        {limit === null
          ? 'carregando…'
          : 'Atual: ' +
            (limit === 0 ? 'sem limite' : limit === 1 ? 'sequencial (1)' : `até ${limit}`) +
            '. Aplica nos próximos runs — o cap do laço em execução pode exigir reiniciar o motor.'}
      </p>
    </Card>
  )
}
