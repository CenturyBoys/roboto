import { useEffect, useState } from 'react'
import { getHygiene, setHygiene, type HygieneConfig } from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Agente de higiene (#472): limiares configuráveis ao vivo — disco ≥ gc_pct → GC do docker;
// build cache ≤ cap_gb; worktrees velhos há > max_age_days → recolhe. Intervalo do tick (s).
// Persiste no app_config (sobrevive restart) e aplica imediatamente ao os.environ do daemon
// (o próximo tick periódico já usa o novo valor — sem reiniciar).

type Field = {
  key: keyof HygieneConfig
  label: string
  hint: string
  unit: string
  min: number
  step: number
  inputMode: 'numeric' | 'decimal'
}

const FIELDS: Field[] = [
  {
    key: 'disk_gc_pct',
    label: 'Limiar de disco para GC (%)',
    hint: 'Disco ≥ este % → roda GC do docker + reaper de worktrees (padrão: 85)',
    unit: '%',
    min: 50,
    step: 1,
    inputMode: 'numeric',
  },
  {
    key: 'build_cache_cap_gb',
    label: 'Teto do build cache do Docker (GB)',
    hint: 'Prune do build cache até ficar abaixo deste teto (padrão: 20)',
    unit: 'GB',
    min: 1,
    step: 1,
    inputMode: 'decimal',
  },
  {
    key: 'worktree_max_age_days',
    label: 'Idade máxima de worktree/clone (dias)',
    hint: 'Worktree ou clone sem uso há mais que N dias → recolhido (padrão: 7)',
    unit: 'dias',
    min: 1,
    step: 1,
    inputMode: 'numeric',
  },
  {
    key: 'hygiene_interval_s',
    label: 'Intervalo do tick de higiene (s)',
    hint: 'Com que frequência o agente verifica o disco (padrão: 1800 s = 30 min)',
    unit: 's',
    min: 60,
    step: 60,
    inputMode: 'numeric',
  },
]

export function HygieneControl() {
  const [cfg, setCfg] = useState<HygieneConfig | null>(null)
  const [drafts, setDrafts] = useState<Partial<Record<keyof HygieneConfig, string>>>({})
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getHygiene()
      .then((c) => setCfg(c))
      .catch(() =>
        setCfg({
          disk_gc_pct: 85,
          build_cache_cap_gb: 20,
          worktree_max_age_days: 7,
          hygiene_interval_s: 1800,
        }),
      )
  }, [])

  function draftFor(field: Field): string {
    return drafts[field.key] ?? (cfg ? String(cfg[field.key]) : '')
  }

  async function salvar(field: Field) {
    const raw = draftFor(field)
    const num =
      field.inputMode === 'decimal' ? parseFloat(raw) : parseInt(raw, 10)
    if (Number.isNaN(num) || num < field.min) {
      toast(`${field.label}: valor inválido (mínimo ${field.min} ${field.unit})`, 'error')
      return
    }
    const prev = cfg
    setBusy(true)
    try {
      const res = await setHygiene({ [field.key]: num })
      setCfg(res)
      setDrafts((d) => ({ ...d, [field.key]: undefined }))
      toast(`${field.label}: ${num} ${field.unit}`, 'success')
    } catch {
      setCfg(prev)
      toast(`Erro ao salvar ${field.label} (token?).`, 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Agente de higiene</CardTitle>
      <p className="mb-4 text-sm text-muted">
        Limiares do agente periódico que monitora o disco e limpa build cache / worktrees velhos
        quando o uso aperta. Altera sem reiniciar o daemon; vale no próximo tick.
      </p>
      <div className="space-y-4">
        {FIELDS.map((field) => (
          <div key={field.key}>
            <label
              htmlFor={`hygiene-${field.key}`}
              className="mb-1 block text-sm font-medium"
            >
              {field.label}
            </label>
            <p className="mb-1.5 text-xs text-muted">{field.hint}</p>
            <div className="flex items-center gap-2">
              <input
                id={`hygiene-${field.key}`}
                type="number"
                min={field.min}
                step={field.step}
                inputMode={field.inputMode}
                disabled={busy || cfg === null}
                value={draftFor(field)}
                onChange={(e) =>
                  setDrafts((d) => ({ ...d, [field.key]: e.target.value }))
                }
                className="w-28 rounded-md border border-border bg-background px-2 py-1 text-sm"
              />
              <span className="text-xs text-muted">{field.unit}</span>
              <button
                type="button"
                disabled={
                  busy ||
                  cfg === null ||
                  draftFor(field) === String(cfg?.[field.key])
                }
                onClick={() => void salvar(field)}
                className="rounded-md border border-border px-2 py-1 text-sm hover:bg-background/60 disabled:opacity-50"
              >
                Salvar
              </button>
            </div>
          </div>
        ))}
      </div>
      {cfg === null && (
        <p className="mt-3 text-xs text-muted">carregando…</p>
      )}
    </Card>
  )
}
