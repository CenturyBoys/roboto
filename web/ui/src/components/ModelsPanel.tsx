import { useEffect, useState } from 'react'
import { getModels, listAccounts, saveModels } from '@/lib/api'
import type { ProviderAccountPublic, StageModel } from '@/types'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Switcher de modelo por ETAPA (trilha I) + seletor de CONTA por papel (multi-provedor, trilha O).
// Cada etapa usa um modelo; o prefixo "conta,modelo" roteia para uma conta de provedor. O picker
// injeta o prefixo e a validação avisa, inline, quando uma assinatura cai num papel de gateway
// (onde ela não funciona). Em branco = default. JEV só vale no restart.

const prefixOf = (value: string) => (value.includes(',') ? value.split(',', 1)[0].trim() : '')
const modelPartOf = (value: string) =>
  value.includes(',') ? value.slice(value.indexOf(',') + 1).trim() : value.trim()

export function ModelsPanel() {
  const [stages, setStages] = useState<StageModel[] | null>(null)
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [accounts, setAccounts] = useState<ProviderAccountPublic[]>([])
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  async function load() {
    try {
      const { stages } = await getModels()
      setStages(stages)
      setDraft(Object.fromEntries(stages.map((s) => [s.key, s.value])))
    } catch {
      toast('Erro ao carregar os modelos (token?).', 'error')
    }
    try {
      setAccounts((await listAccounts()).accounts ?? [])
    } catch {
      /* contas são opcionais aqui — sem elas o campo segue como texto livre */
    }
  }
  useEffect(() => {
    void load()
  }, [])

  const dirty = stages?.some((s) => (draft[s.key] ?? '') !== s.value) ?? false

  // aviso de escopo: assinatura (serve motor, não gateway) escolhida num papel de gateway não roda.
  function scopeWarning(stage: StageModel, value: string): string {
    const prefix = prefixOf(value)
    if (!prefix) return ''
    const acc = accounts.find((a) => a.id === prefix)
    if (!acc) return '' // id cru do ccr (não é conta interceptada) — sem aviso
    if (stage.scope === 'gateway' && acc.supports_engine && !acc.supports_gateway)
      return `"${acc.id}" é assinatura — só vale no motor. Em ${stage.label} (gateway) use uma conta com API key.`
    return ''
  }

  function pickAccount(key: string, accountId: string) {
    setDraft((d) => {
      const current = d[key] ?? ''
      const model = modelPartOf(current)
      return { ...d, [key]: accountId ? `${accountId},${model}` : model }
    })
  }

  async function save() {
    if (!stages) return
    const updates: Record<string, string> = {}
    for (const s of stages) {
      const v = draft[s.key] ?? ''
      if (v !== s.value) updates[s.key] = v
    }
    if (Object.keys(updates).length === 0) return
    setBusy(true)
    try {
      const res = await saveModels(updates)
      setStages(res.stages)
      setDraft(Object.fromEntries(res.stages.map((s) => [s.key, s.value])))
      const restart = Object.keys(updates).some(
        (k) => res.stages.find((s) => s.key === k)?.live === false,
      )
      toast(restart ? 'Aplicado — JEV só vale no próximo restart.' : 'Modelos aplicados ao vivo ⚡', 'success')
    } catch {
      toast('Erro ao aplicar os modelos.', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Modelos por etapa — troca sem restart</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Cada etapa usa um modelo. Edite e <b>aplique ao vivo</b> (persiste no banco). Em branco =
        default. Use o seletor de <b>conta</b> para rotear por provedor.{' '}
        <span className="text-accent">JEV</span> só vale no próximo restart.
      </p>

      {accounts.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1 text-xs text-muted">
          <span>contas:</span>
          {accounts.map((a) => (
            <span key={a.id} className="rounded border border-border px-1.5 py-0.5 font-mono">
              {a.id}
              <span className="ml-1 opacity-60">{a.supports_gateway ? 'gw' : 'motor'}</span>
            </span>
          ))}
        </div>
      )}

      {stages === null && <p className="text-muted">carregando…</p>}

      <div className="flex flex-col gap-3">
        {stages?.map((s) => {
          const value = draft[s.key] ?? ''
          const warn = scopeWarning(s, value)
          return (
            <div key={s.key} className="rounded-lg border border-border p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium">{s.label}</span>
                <div className="flex items-center gap-2">
                  <span className="rounded bg-background px-1 text-[10px] uppercase tracking-wide text-muted">
                    {s.scope === 'engine' ? 'motor' : 'gateway'}
                  </span>
                  <span className={s.live ? 'text-xs text-green-300' : 'text-xs text-accent'}>
                    {s.live ? 'ao vivo' : 'restart'}
                  </span>
                </div>
              </div>
              <div className="mt-1 flex gap-1">
                {accounts.length > 0 && (
                  <select
                    value={prefixOf(value)}
                    onChange={(e) => pickAccount(s.key, e.target.value)}
                    className="rounded border border-border bg-background px-1 py-1 text-xs outline-none focus:border-accent"
                    title="rotear esta etapa por uma conta de provedor"
                  >
                    <option value="">conta…</option>
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.id}
                      </option>
                    ))}
                  </select>
                )}
                <input
                  value={value}
                  placeholder={`default: ${s.default || '(do motor)'}`}
                  onChange={(e) => setDraft((d) => ({ ...d, [s.key]: e.target.value }))}
                  className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
                />
              </div>
              {warn && <div className="mt-1 text-xs text-amber-400">⚠ {warn}</div>}
              <div className="mt-1 text-xs text-muted">
                efetivo: <span className="font-mono text-foreground">{s.effective}</span>
                <span className="ml-2 font-mono opacity-60">{s.key}</span>
              </div>
            </div>
          )
        })}
      </div>

      <div className="mt-4">
        <Button variant="default" disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? 'aplicando…' : 'Aplicar ao vivo'}
        </Button>
      </div>
    </Card>
  )
}
