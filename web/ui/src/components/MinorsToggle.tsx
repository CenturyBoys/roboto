import { useEffect, useState } from 'react'
import { getFlags, setCloseMinors } from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Toggle ao vivo: polir ressalvas MENORES de um PR aprovado (0 bloqueador). Uma passada bounded —
// menor NUNCA bloqueia/falha; é polimento opcional. Desligado = aceita os menores e segue.
export function MinorsToggle() {
  const [on, setOn] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getFlags()
      .then((f) => setOn(!!f.close_minors))
      .catch(() => setOn(false))
  }, [])

  async function toggle() {
    const next = !on
    const prev = on
    setOn(next)
    setBusy(true)
    try {
      const res = await setCloseMinors(next)
      setOn(!!res.close_minors)
      toast(next ? 'Polimento de menores: ligado' : 'Polimento de menores: desligado', 'success')
    } catch {
      setOn(prev)
      toast('Erro ao mudar o toggle (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Polir ressalvas menores</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Quando o review aprova (0 bloqueador) mas sobram <b>menores</b>, o motor faz{' '}
        <b>uma passada</b> de polimento antes de finalizar. Menor nunca bloqueia — isto é só
        acabamento opcional, e custa token. Desligado = aceita as ressalvas e segue.
      </p>
      <button
        type="button"
        disabled={busy || on === null}
        onClick={() => void toggle()}
        aria-pressed={!!on}
        className={
          'flex w-full items-center justify-between rounded-lg border p-3 text-left transition ' +
          (on ? 'border-accent bg-accent/10' : 'border-border hover:border-border/70') +
          (busy ? ' opacity-60' : '')
        }
      >
        <span className={'text-sm font-medium ' + (on ? 'text-accent' : 'text-foreground')}>
          {on === null ? 'carregando…' : on ? 'Ligado ✨' : 'Desligado'}
        </span>
        <span
          className={
            'relative h-6 w-11 rounded-full transition ' + (on ? 'bg-accent' : 'bg-border')
          }
        >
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
