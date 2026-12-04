import { useState } from 'react'
import { addConnection, type Connection } from '@/lib/connections'
import { probeHealth, ApiError } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Icon } from '@/components/ui/icon'

const INPUT =
  'mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm outline-none focus:border-accent'

// Conectar a um backend Potter. Hoje: URL + rótulo + token. O `method` já existe pra o próximo
// corte (login Usuário/Senha e Google) entrar SEM mexer no chrome — o login só emite o token que
// `addConnection` já consome. Não renderizamos botões mortos (Google desligado corrói confiança).
type Method = 'token' | 'password' | 'google'

export function ConnectDialog({
  onClose,
  onConnected,
}: {
  onClose: () => void
  onConnected: (c: Connection) => void
}) {
  const [method] = useState<Method>('token')
  const [url, setUrl] = useState('')
  const [label, setLabel] = useState('')
  const [token, setToken] = useState('')
  const [show, setShow] = useState(false)
  const [busy, setBusy] = useState(false)
  const [erro, setErro] = useState('')

  const urlOk = url.trim() === '' || /^https?:\/\/.+/i.test(url.trim())
  const podeConectar = urlOk && token.trim() !== '' && !busy

  async function conectar() {
    setBusy(true)
    setErro('')
    const norm = { url: url.trim().replace(/\/+$/, ''), token: token.trim() }
    try {
      await probeHealth(norm) // testa antes de salvar: credencial/URL ruim não vira conexão fantasma
      const c = addConnection({ label, ...norm }) // já ativa a nova
      onConnected(c)
      onClose()
    } catch (e) {
      setErro(
        e instanceof ApiError && e.status === 401
          ? 'token recusado (401)'
          : 'backend inacessível — confira a URL',
      )
      setBusy(false)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4"
      onClick={onClose}
      data-testid="connect-dialog"
    >
      <div
        className="w-[min(92vw,420px)] rounded-2xl border border-border bg-surface p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold">Conectar a um Potter</h2>
          <Button variant="ghost" size="icon" aria-label="fechar" onClick={onClose}>
            <Icon name="close" />
          </Button>
        </div>

        {/* segmented control: só o segmento Token por ora (Usuário/Senha e Google no próximo corte) */}
        <div className="mt-3 inline-flex rounded-lg border border-border bg-background p-0.5 text-xs">
          <span className="rounded-md bg-surface px-3 py-1 font-medium" aria-current="true">
            Token
          </span>
        </div>

        <div className="mt-4 flex flex-col gap-3">
          <div>
            <label className="text-xs text-muted">URL do backend</label>
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              type="url"
              placeholder="https://potter.exemplo.com"
              className={INPUT}
              data-testid="connect-url"
            />
            <p className="mt-1 text-[11px] text-muted">vazio = este servidor</p>
          </div>
          <div>
            <label className="text-xs text-muted">Rótulo</label>
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              type="text"
              placeholder="produção"
              className={INPUT}
            />
            <p className="mt-1 text-[11px] text-muted">como você vai chamar este agente</p>
          </div>
          <div>
            <label className="text-xs text-muted">Token</label>
            <div className="relative">
              <input
                value={token}
                onChange={(e) => setToken(e.target.value)}
                type={show ? 'text' : 'password'}
                placeholder="CONSOLE_TOKEN"
                className={INPUT}
                data-testid="connect-token"
              />
              <button
                type="button"
                onClick={() => setShow((s) => !s)}
                aria-label={show ? 'ocultar token' : 'mostrar token'}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
              >
                <Icon name="eye" />
              </button>
            </div>
          </div>
          {method !== 'token' && null /* placeholder: campos de login do próximo corte */}
        </div>

        {erro && <p className="mt-3 text-xs text-destructive">{erro}</p>}

        <div className="mt-5 flex items-center justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancelar
          </Button>
          <Button
            variant="default"
            size="sm"
            disabled={!podeConectar}
            onClick={conectar}
            data-testid="connect-submit"
          >
            {busy ? 'testando…' : 'Conectar'}
          </Button>
        </div>
      </div>
    </div>
  )
}
