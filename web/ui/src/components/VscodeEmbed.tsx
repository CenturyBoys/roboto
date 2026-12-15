import { useEffect, useState } from 'react'
import { getVscodeStatus, startVscode, type VscodeStatus } from '@/lib/api'
import { Button } from './ui/button'
import { useToast } from './ui/toast'

// Logo OFICIAL do VS Code (mesmo SVG inline do card de configuração — sem CDN, licença Microsoft).
function VscodeIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="#0098FF" aria-hidden role="img">
      <path d="M23.15 2.587 18.21.21a1.494 1.494 0 0 0-1.705.29l-9.46 8.63-4.12-3.128a.999.999 0 0 0-1.276.057L.327 7.261A1 1 0 0 0 .326 8.74L3.899 12 .326 15.26a1 1 0 0 0 .001 1.479L1.65 17.94a.999.999 0 0 0 1.276.057l4.12-3.128 9.46 8.63a1.492 1.492 0 0 0 1.704.29l4.942-2.377A1.5 1.5 0 0 0 24 20.06V3.939a1.5 1.5 0 0 0-.85-1.352zm-5.146 14.861L10.826 12l7.178-5.448v10.896z" />
    </svg>
  )
}

// VS Code web EMBUTIDO no cockpit (#455): um OVERLAY DE TELA CHEIA (fixed inset-0) dentro da MESMA
// janela do app — não é nova aba nem página separada com o chrome do cockpit em volta. O iframe do
// code-server (volume /work do motor) ocupa a tela toda; fecha num X flutuante no canto, voltando
// exatamente pra onde o usuário estava. O code-server não manda X-Frame-Options nem CSP
// frame-ancestors restritivo → embuti cross-origin sem proxy (a 1ª carga mostra a senha e depois o
// editor, tudo dentro do frame). Fecha também no Esc.
export function VscodeEmbed({ onClose }: { onClose: () => void }) {
  const [state, setState] = useState<VscodeStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getVscodeStatus()
      .then(setState)
      .catch(() => setState(null))
  }, [])

  // Esc fecha o overlay (padrão de modal/tela cheia).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  async function ligar() {
    if (busy) return
    setBusy(true)
    try {
      const res = await startVscode()
      setState(res) // backend devolve o status novo — o iframe monta assim que running:true
      toast('VS Code web ligado ✓', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao ligar o VS Code web.', 'error')
    } finally {
      setBusy(false)
    }
  }

  function abrirNovaAba() {
    if (state?.url) window.open(state.url, '_blank')
  }

  const running = state?.running ?? false
  const url = state?.url ?? ''

  return (
    <div
      data-testid="vscode-overlay"
      role="dialog"
      aria-modal="true"
      aria-label="VS Code web"
      className="fixed inset-0 z-50 flex flex-col bg-background"
    >
      {/* iframe EM TELA CHEIA quando ligado; senão o estado "desligado → Ligar". Os dois ocupam todo
          o overlay (h-full w-full) — o editor precisa da tela inteira pra ser usável. */}
      {running && url ? (
        <iframe
          src={url}
          title="VS Code web"
          // permissivo de propósito: é o NOSSO code-server. Scripts/forms/same-origin (p/ o login e
          // a sessão do editor), popups/downloads/clipboard — restringir quebra o editor.
          sandbox="allow-scripts allow-forms allow-same-origin allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals"
          allow="clipboard-read; clipboard-write; fullscreen"
          className="h-full w-full flex-1 border-0"
        />
      ) : (
        <div className="flex h-full w-full flex-1 flex-col items-center justify-center gap-4 p-8 text-center">
          <VscodeIcon className="h-12 w-12 opacity-80" />
          <div className="space-y-1">
            <p className="text-sm font-medium">VS Code desligado</p>
            <p className="max-w-sm text-sm text-muted">
              Ligue o container para editar no navegador os arquivos do motor, ou faça isso pelo card
              de configuração.
            </p>
          </div>
          <Button type="button" onClick={() => void ligar()} disabled={busy || state === null}>
            {busy ? 'aguarde…' : 'Ligar VS Code'}
          </Button>
          {state === null && <p className="text-xs text-muted">carregando…</p>}
        </div>
      )}

      {/* controles FLUTUANTES no canto superior direito, por cima do iframe: "nova aba" (opcional) +
          X pra fechar. z acima do frame; o X devolve o usuário pra onde ele estava no cockpit. */}
      <div className="absolute right-3 top-3 z-10 flex items-center gap-2">
        {running && (
          <button
            type="button"
            onClick={abrirNovaAba}
            aria-label="abrir em nova aba"
            title="Abrir o VS Code web numa nova aba"
            className="rounded-lg border border-border bg-surface/90 px-3 py-2 text-xs font-medium text-foreground shadow-md backdrop-blur hover:border-accent"
          >
            Abrir em nova aba
          </button>
        )}
        <button
          type="button"
          onClick={onClose}
          aria-label="fechar"
          title="Fechar o VS Code (Esc)"
          className="flex h-9 w-9 items-center justify-center rounded-lg border border-border bg-surface/90 text-lg leading-none text-foreground shadow-md backdrop-blur hover:border-accent"
        >
          ✕
        </button>
      </div>
    </div>
  )
}
