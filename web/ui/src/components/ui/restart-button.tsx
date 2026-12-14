import * as React from 'react'
import { getHealth, restartDaemon } from '@/lib/api'
import { Button } from './button'
import { useToast } from './toast'

// Botão "Reiniciar para aplicar" (#455): dispara o /restart (o daemon encerra), sonda /healthz até
// o daemon voltar (Docker restart: unless-stopped) e recarrega a página. Os tempos são injetáveis
// (props) p/ o teste ser determinístico; os defaults valem na app.
type Props = {
  label?: string
  pollMs?: number // intervalo entre sondagens do /healthz
  firstDelayMs?: number // espera inicial p/ dar tempo do daemon CAIR antes da 1ª sondagem
  deadlineMs?: number // teto: se não voltar a tempo, avisa e reabilita
}

export function RestartButton({
  label = 'Reiniciar para aplicar',
  pollMs = 2000,
  firstDelayMs = 3000,
  deadlineMs = 90000,
}: Props) {
  const [busy, setBusy] = React.useState(false)
  const toast = useToast()

  async function run() {
    if (busy) return
    setBusy(true)
    toast('Reiniciando o daemon… aguarde', 'warning')
    try {
      // o servidor morre no meio da resposta → o fetch provavelmente rejeita; ESPERADO, engole.
      await restartDaemon()
    } catch {
      /* esperado: o daemon encerrou antes de responder */
    }
    // dá um tempo p/ o processo cair; depois sonda /healthz até voltar (deadline ~90s).
    const deadline = Date.now() + deadlineMs
    await new Promise((r) => setTimeout(r, firstDelayMs))
    const poll = async () => {
      try {
        await getHealth() // resolveu → o daemon voltou
        window.location.reload()
        return
      } catch {
        /* ainda caído */
      }
      if (Date.now() >= deadline) {
        toast('O daemon não voltou a tempo — recarregue manualmente.', 'error')
        setBusy(false)
        return
      }
      setTimeout(() => void poll(), pollMs)
    }
    await poll()
  }

  return (
    <Button type="button" disabled={busy} onClick={() => void run()}>
      {busy ? 'reiniciando…' : label}
    </Button>
  )
}
