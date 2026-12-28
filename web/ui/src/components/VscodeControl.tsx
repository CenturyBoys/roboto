import { useEffect, useState } from 'react'
import {
  getVscodeStatus,
  setVscodePassword,
  startVscode,
  stopVscode,
  type VscodeStatus,
} from '@/lib/api'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { useToast } from './ui/toast'
import { VscodeEmbed } from './VscodeEmbed'

// Logo OFICIAL do VS Code como SVG INLINE (azul #0098FF). Não usamos CDN aqui de propósito: o Simple
// Icons removeu o ícone do VS Code (licença Microsoft) → a URL dava 404 e nem o fallback aparecia.
// Inline sempre renderiza, inclusive offline/PWA. Deixa o card identificável de relance.
function VscodeIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="#0098FF" aria-hidden role="img">
      <path d="M23.15 2.587 18.21.21a1.494 1.494 0 0 0-1.705.29l-9.46 8.63-4.12-3.128a.999.999 0 0 0-1.276.057L.327 7.261A1 1 0 0 0 .326 8.74L3.899 12 .326 15.26a1 1 0 0 0 .001 1.479L1.65 17.94a.999.999 0 0 0 1.276.057l4.12-3.128 9.46 8.63a1.492 1.492 0 0 0 1.704.29l4.942-2.377A1.5 1.5 0 0 0 24 20.06V3.939a1.5 1.5 0 0 0-.85-1.352zm-5.146 14.861L10.826 12l7.178-5.448v10.896z" />
    </svg>
  )
}

// VS Code web (code-server, #455): o operador Liga / Abre / Desliga o container do code-server
// DIRETO do cockpit (sem terminal). Ele edita no navegador os MESMOS arquivos que o motor vê — o
// volume /work (mesma ideia do GitHub Codespaces). O daemon gerencia o container via docker socket.
// `running` = está no ar; `url` = onde abrir. "Abrir" fica desabilitado enquanto não está ligado.
export function VscodeControl() {
  const [state, setState] = useState<VscodeStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [embed, setEmbed] = useState(false) // VS Code EMBUTIDO (#455): overlay de tela cheia no cockpit
  const [password, setPassword] = useState('') // senha do code-server, configurável aqui
  const [savingPw, setSavingPw] = useState(false)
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

  async function salvarSenha() {
    if (savingPw || !password.trim()) return
    setSavingPw(true)
    try {
      const res = await setVscodePassword(password)
      setState(res) // backend recria o container se estava no ar; devolve o status novo
      setPassword('')
      toast(
        running ? 'Senha salva e VS Code recriado ✓' : 'Senha salva ✓ (vale ao ligar)',
        'success',
      )
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao salvar a senha.', 'error')
    } finally {
      setSavingPw(false)
    }
  }

  const running = state?.running ?? false

  return (
    <>
    <Card>
      <div className="mb-1 flex items-center gap-2.5">
        <VscodeIcon className="h-7 w-7 shrink-0" />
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
          onClick={() => setEmbed(true)}
          disabled={!running}
          title={
            running
              ? 'Abrir o VS Code web EMBUTIDO, aqui na tela do cockpit'
              : 'Ligue primeiro para abrir'
          }
        >
          Abrir aqui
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

      {/* senha do code-server, configurável aqui (cifrada no servidor). Trocar com o VS Code no ar
          recria o container — a senha é backeada na criação. */}
      <div className="mt-4 border-t border-border pt-3">
        <label htmlFor="vscode-password" className="mb-1 block text-sm font-medium">
          Senha de acesso
          {state?.has_password != null && (
            <span className="ml-2 text-xs font-normal text-muted">
              {state.has_password ? '(definida)' : '(usando o default)'}
            </span>
          )}
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <Input
            id="vscode-password"
            type="password"
            autoComplete="new-password"
            placeholder="nova senha"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="max-w-xs"
          />
          <Button
            type="button"
            variant="ghost"
            onClick={() => void salvarSenha()}
            disabled={savingPw || !password.trim()}
            title={running ? 'Salva e recria o VS Code com a senha nova' : 'Salva; vale no próximo Ligar'}
          >
            {savingPw ? 'salvando…' : 'Salvar senha'}
          </Button>
        </div>
      </div>

      {state === null && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
    {/* overlay de tela cheia (#455): VS Code EMBUTIDO na MESMA janela do cockpit */}
    {embed && <VscodeEmbed onClose={() => setEmbed(false)} />}
    </>
  )
}
