import { useEffect, useState } from 'react'
import { getFlags, setAutoMerge } from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Toggle ao vivo do AUTO-MERGE: PR aprovado (0 bloqueador) + CI verde → mergeado sozinho (squash).
// Inverte a invariante D7 ("merge sempre humano") — é o ÚLTIMO gate sobre o CÓDIGO. Default OFF.
export function AutoMergeToggle() {
  const [on, setOn] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getFlags()
      .then((f) => setOn(!!f.auto_merge))
      .catch(() => setOn(false))
  }, [])

  async function toggle() {
    const next = !on
    const prev = on
    setOn(next)
    setBusy(true)
    try {
      const res = await setAutoMerge(next)
      setOn(!!res.auto_merge)
      toast(next ? 'Auto-merge: LIGADO ⚠️' : 'Auto-merge: desligado', next ? 'error' : 'success')
    } catch {
      setOn(prev)
      toast('Erro ao mudar o toggle (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Auto-merge de PR aprovado ⚠️</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Quando a review aprova (0 bloqueador) <b>e</b> o CI fica verde, o fleet <b>mergeia o PR
        sozinho</b> (squash). Isso <b>inverte o "merge sempre humano"</b> — é o último olho sobre o
        código antes do <code>develop</code>. A review é por LLM e não é perfeita. Ligue só com
        confiança. Desligado = você aprova cada PR.
      </p>
      <button
        type="button"
        disabled={busy || on === null}
        onClick={() => void toggle()}
        aria-pressed={!!on}
        className={
          'flex w-full items-center justify-between rounded-lg border p-3 text-left transition ' +
          (on ? 'border-destructive bg-destructive/10' : 'border-border hover:border-border/70') +
          (busy ? ' opacity-60' : '')
        }
      >
        <span className={'text-sm font-medium ' + (on ? 'text-destructive' : 'text-foreground')}>
          {on === null ? 'carregando…' : on ? 'LIGADO — fleet mergeia sozinho ⚠️' : 'Desligado (merge é seu)'}
        </span>
        <span className={'relative h-6 w-11 rounded-full transition ' + (on ? 'bg-destructive' : 'bg-border')}>
          <span
            className={
              'absolute top-0.5 h-5 w-5 rounded-full bg-white transition ' +
              (on ? 'left-[22px]' : 'left-0.5')
            }
          />
        </span>
      </button>
    </Card>
  )
}
