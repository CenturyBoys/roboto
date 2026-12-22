import { useState } from 'react'
import { allowSecret } from '@/lib/api'
import { Button } from './ui/button'
import { Card, CardLabel } from './ui/card'
import { ConfirmDialog } from './ui/confirm-dialog'

// Balão de LIBERAÇÃO do secret-scan (#455): quando o scan barra o push, a ação de "liberar
// falso-positivo" vive INLINE na timeline (último balão, igual ao balcão de DoR) — faz parte da
// conversa/processo, não é um painel solto no header. A liberação é AUDITADA (confirmação) e de
// alto impacto: adiciona os arquivos barrados à allowlist POR CAMINHO (nunca o valor cru), o
// backend emite o evento 🔓 na própria timeline e reenfileira o run. Nunca renderiza o segredo.
export function SecretGate({
  id,
  paths,
  onLiberated,
}: {
  id: number
  paths: string[]
  onLiberated: () => void
}) {
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  async function doLiberate() {
    setBusy(true)
    setMsg(null)
    try {
      await allowSecret(id)
      setMsg('Falso-positivo liberado — reprocessando o push; acompanhe o progresso.')
      onLiberated() // recarrega o feed: o evento 🔓 + o run reenfileirado aparecem na hora
    } catch {
      setMsg('Não deu p/ liberar — tente de novo.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card data-testid="exec-secret-alert" className="bg-surface">
      <p className="text-sm font-semibold text-warning">🔒 secret-scan barrou o push</p>
      <p className="mt-1 text-xs text-muted">
        O diff tem algo com cara de credencial. Se for um FALSO-POSITIVO (ex.: chave pública por
        design), libere por caminho — o(s) arquivo(s) entram na allowlist e o push é reprocessado.
      </p>
      {paths.length > 0 && (
        <div className="mt-2">
          <CardLabel>Arquivo(s) barrado(s):</CardLabel>
          <ul role="list" data-testid="exec-secret-paths" className="space-y-0.5 text-xs text-muted">
            {paths.map((p) => (
              <li key={p} className="font-mono">
                {p}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button
          data-testid="exec-allow-secret"
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => setConfirming(true)}
        >
          Liberar como público (falso-positivo)
        </Button>
        {msg && <span className="text-xs text-accent">{msg}</span>}
      </div>

      <ConfirmDialog
        open={confirming}
        onOpenChange={(o) => !o && setConfirming(false)}
        title="Liberar o push como falso-positivo?"
        description={
          <>
            Use só se for FALSO-POSITIVO (ex.: chave pública por design). O(s) arquivo(s)
            {paths.length > 0 ? ` (${paths.join(', ')}) ` : ' '}
            entram na allowlist por caminho e o push é reprocessado. A ação fica auditada na timeline.
          </>
        }
        confirmLabel="Liberar push"
        onConfirm={() => void doLiberate()}
      />
    </Card>
  )
}
