import { useEffect, useState } from 'react'
import { getVscodeStatus, startVscode, stopVscode, type VscodeStatus } from '@/lib/api'
import { BrandLogo } from './ui/brand-logo'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// logo oficial do VS Code (CDN simpleicons; offline/PWA cai no fallback da inicial). Deixa o card
// VISUAL — identificável de relance entre os outros cards de configuração.
const VSCODE_LOGO = 'https://cdn.simpleicons.org/visualstudiocode/0078D4'

// VS Code web (code-server, #455): o operador Liga / Abre / Desliga o container do code-server
// DIRETO do cockpit (sem terminal). Ele edita no navegador os MESMOS arquivos que o motor vê — o
// volume /work (mesma ideia do GitHub Codespaces). O daemon gerencia o container via docker socket.
// `running` = está no ar; `url` = onde abrir. "Abrir" fica desabilitado enquanto não está ligado.
export function VscodeControl() {
  const [state, setState] = useState<VscodeStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getVscodeStatus()
      .then(setState)
      .catch(() => setState(null))
  }, [])

  async function ligar() {
    if (busy) return
    setBusy(true)
    try {
      const res = await startVscode()
      setState(res) // o backend devolve o status novo (poll/refresh embutido)
      toast('VS Code web ligado ✓', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao ligar o VS Code web.', 'error')
    } finally {
      setBusy(false)
    }
  }

  async function desligar() {
    if (busy) return
    setBusy(true)
    try {
      const res = await stopVscode()
      setState(res)
      toast('VS Code web desligado.', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao desligar o VS Code web.', 'error')
    } finally {
      setBusy(false)
    }
  }

  function abrir() {
    if (state?.url) window.open(state.url, '_blank')
  }

  const running = state?.running ?? false

  return (
    <Card>
      <div className="mb-1 flex items-center gap-2.5">
        <BrandLogo src={VSCODE_LOGO} label="VS Code" className="h-7 w-7" />
        <CardTitle>VS Code web (workspace do motor)</CardTitle>
      </div>
      <p className="mb-3 text-sm text-muted">
        Edita no navegador os <b>MESMOS arquivos</b> que o motor vê — o volume <code>/work</code>{' '}
        (mesma ideia do <b>GitHub Codespaces</b>). Ligue, abra e desligue por aqui, sem terminal.
      </p>

      <div className="mb-3 flex items-center gap-2">
        <span
          aria-hidden
          className={'h-2.5 w-2.5 rounded-full ' + (running ? 'bg-success' : 'bg-muted')}
        />
        <span className={'text-sm font-medium ' + (running ? 'text-success' : 'text-muted')}>
          {running ? 'ligado' : 'desligado'}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" onClick={() => void ligar()} disabled={busy || running}>
          {busy ? 'aguarde…' : 'Ligar'}
        </Button>
        <Button
          type="button"
          variant="ghost"
          onClick={abrir}
          disabled={!running}
          title={running ? 'Abrir o VS Code web numa nova aba' : 'Ligue primeiro para abrir'}
        >
          Abrir
        </Button>
        <Button type="button" variant="ghost" onClick={() => void desligar()} disabled={busy || !running}>
          Desligar
        </Button>
      </div>

      {state === null && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
  )
}
