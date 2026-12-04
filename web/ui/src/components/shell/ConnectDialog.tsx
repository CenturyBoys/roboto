import { useState } from 'react'
import { addConnection, type Connection } from '@/lib/connections'
import { probeHealth, ApiError } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Icon } from '@/components/ui/icon'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import { Field } from '@/components/ui/field'
import { Input } from '@/components/ui/input'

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
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o) onClose() // Escape / clicar fora / X → fecha (foco volta ao gatilho via Radix)
      }}
    >
      <DialogContent data-testid="connect-dialog">
        <DialogTitle>Conectar a um Potter</DialogTitle>

        {/* segmented control: só o segmento Token por ora (Usuário/Senha e Google no próximo corte) */}
        <div className="mt-3 inline-flex rounded-lg border border-border bg-background p-0.5 text-xs">
          <span className="rounded-md bg-surface px-3 py-1 font-medium" aria-current="true">
            Token
          </span>
        </div>

        <div className="mt-4 flex flex-col gap-3">
          <Field label="URL do backend" hint="vazio = este servidor">
            <Input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              type="url"
              placeholder="https://potter.exemplo.com"
              data-testid="connect-url"
            />
          </Field>
          <Field label="Rótulo" hint="como você vai chamar este agente">
            <Input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              type="text"
              placeholder="produção"
            />
          </Field>
          {/* Token tem adorno (olho); label explícito, pois o controle não é o filho direto do Field */}
          <div className="flex flex-col gap-1">
            <label htmlFor="connect-token-input" className="text-xs text-muted">
              Token
            </label>
            <div className="relative">
              <Input
                id="connect-token-input"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                type={show ? 'text' : 'password'}
                placeholder="CONSOLE_TOKEN"
                className="pr-9"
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
      </DialogContent>
    </Dialog>
  )
}
