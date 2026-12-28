import { useEffect, useState } from 'react'
import {
  approveUpdate,
  getUpdate,
  setUpdateConfig,
  type UpdateState,
} from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Auto-update (#501, ADR-0002): mostra a versão corrente e a PROPOSTA de atualização detectada pelo
// tick. Nada sobe sem clique humano — o botão "Atualizar" aprova (grava UPDATE_APPROVED); o swap em
// si (drena + migra + recria via sidecar) é a #502. Canal e token de pull (GHCR privado) editáveis.

const CANAIS = ['stable', 'beta', 'dogfood'] as const

export function UpdateControl() {
  const [state, setState] = useState<UpdateState | null>(null)
  const [busy, setBusy] = useState(false)
  const [tokenDraft, setTokenDraft] = useState('')
  const toast = useToast()

  function carregar() {
    getUpdate()
      .then((s) => setState(s))
      .catch(() => setState(null))
  }
  useEffect(carregar, [])

  async function aprovar() {
    if (!state?.proposal) return
    setBusy(true)
    try {
      await approveUpdate(state.proposal.version)
      toast(`Atualização para v${state.proposal.version} aprovada`, 'success')
      carregar()
    } catch {
      toast('Erro ao aprovar a atualização (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  async function trocarCanal(canal: string) {
    setBusy(true)
    try {
      const res = await setUpdateConfig({ channel: canal })
      setState((s) => (s ? { ...s, channel: res.channel } : s))
      toast(`Canal: ${res.channel}`, 'success')
    } catch {
      toast('Erro ao trocar o canal.', 'error')
    } finally {
      setBusy(false)
    }
  }

  async function salvarToken() {
    setBusy(true)
    try {
      const res = await setUpdateConfig({ ghcr_pull_token: tokenDraft })
      setState((s) => (s ? { ...s, pull_token_set: res.pull_token_set } : s))
      setTokenDraft('')
      toast('Token de pull atualizado', 'success')
    } catch {
      toast('Erro ao salvar o token.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const proposta = state?.proposal ?? null
  const aprovada = state?.approved ?? null

  return (
    <Card>
      <CardTitle>Atualização do sistema</CardTitle>
      <p className="mb-4 text-sm text-muted">
        A frota verifica o canal de release e PROPÕE a atualização aqui. Nada sobe sem o seu clique.
      </p>

      <p className="mb-3 text-sm" data-testid="update-current">
        Versão atual: <span className="font-medium">{state?.current_version ?? '…'}</span>
      </p>

      {proposta ? (
        <div className="mb-4 rounded-md border border-border p-3" data-testid="update-proposal">
          <p className="text-sm font-medium">
            Nova versão disponível: v{proposta.version}
          </p>
          <div className="mt-1 flex flex-wrap gap-2 text-xs">
            {proposta.breaking && (
              <span className="rounded bg-red-500/15 px-1.5 py-0.5 text-red-400">
                ⚠️ breaking
              </span>
            )}
            <span
              className={
                proposta.rollback_safe
                  ? 'rounded bg-green-500/15 px-1.5 py-0.5 text-green-400'
                  : 'rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-400'
              }
            >
              {proposta.rollback_safe ? 'rollback seguro' : 'sem rollback fácil'}
            </span>
            <span className="text-muted">{proposta.migrations.length} migration(s)</span>
          </div>
          {proposta.html_url && (
            <a
              href={proposta.html_url}
              target="_blank"
              rel="noreferrer"
              className="mt-1 inline-block text-xs text-accent underline"
            >
              ver release
            </a>
          )}
          <div className="mt-3">
            <button
              type="button"
              disabled={busy}
              onClick={() => void aprovar()}
              className="rounded-md bg-accent px-3 py-2 text-sm text-accent-foreground hover:bg-accent/90 disabled:opacity-50"
            >
              Atualizar para v{proposta.version}
            </button>
          </div>
        </div>
      ) : (
        <p className="mb-4 text-sm text-muted" data-testid="update-none">
          Nenhuma atualização pendente no canal.
        </p>
      )}

      {aprovada && (
        <p className="mb-4 text-xs text-amber-400" data-testid="update-approved">
          Atualização v{aprovada.version} aprovada — aguardando a troca (swap).
        </p>
      )}

      <div className="space-y-3 border-t border-border pt-3">
        <div>
          <label htmlFor="update-channel" className="mb-1 block text-sm font-medium">
            Canal de release
          </label>
          <select
            id="update-channel"
            value={state?.channel ?? 'stable'}
            disabled={busy || state === null}
            onChange={(e) => void trocarCanal(e.target.value)}
            className="rounded-md border border-border bg-background px-2 py-1 text-sm"
          >
            {CANAIS.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="update-token" className="mb-1 block text-sm font-medium">
            Token de pull do GHCR (imagem privada)
          </label>
          <p className="mb-1.5 text-xs text-muted">
            {state?.pull_token_set ? 'Um token está configurado.' : 'Nenhum token configurado.'} O
            valor nunca é exibido; informe um novo para trocar (ex.: expirou).
          </p>
          <div className="flex items-center gap-2">
            <input
              id="update-token"
              type="password"
              autoComplete="off"
              value={tokenDraft}
              disabled={busy}
              onChange={(e) => setTokenDraft(e.target.value)}
              className="w-56 rounded-md border border-border bg-background px-2 py-1 text-sm"
            />
            <button
              type="button"
              disabled={busy || tokenDraft === ''}
              onClick={() => void salvarToken()}
              className="rounded-md border border-border px-2 py-1 text-sm hover:bg-background/60 disabled:opacity-50"
            >
              Salvar
            </button>
          </div>
        </div>
      </div>
    </Card>
  )
}
