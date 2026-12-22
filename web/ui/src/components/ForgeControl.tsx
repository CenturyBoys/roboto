import { useEffect, useState } from 'react'
import { genSshKey, getForge, setForge, type ForgeState } from '@/lib/api'
import { BrandLogo } from './ui/brand-logo'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { ConfirmDialog, useConfirm } from './ui/confirm-dialog'
import { Field } from './ui/field'
import { Input } from './ui/input'
import { RestartButton } from './ui/restart-button'
import { useToast } from './ui/toast'

// Code forge (trilha Q, #456): onde os PRs/CI/git do fleet vivem — GitHub (padrão) × GitLab (merge
// requests + pipelines). EIXO SEPARADO da origem da issue (card "Origem das issues"): a issue pode
// vir do Jira enquanto os PRs vivem no GitLab. Troca ao vivo PERSISTE no app_config e vale no
// PRÓXIMO restart (o daemon escolhe o forge no boot) — não troca o forge em execução.
// `enabled` NÃO é estático: um forge é SELECIONÁVEL sse está em `state.configured` (github sempre;
// gitlab só quando o token/host estão configurados — fiação Q5). Este mapa é só logo/label/hint.
// `logo` = URL de CDN (não self-hosted); offline/PWA mostra só o fallback (inicial do rótulo). GitHub
// usa a variante branca (o ícone preto da marca some no tema escuro).
// A CREDENCIAL git do forge (token + SSH, #455) MORA neste card: o seletor em cima, a credencial
// embaixo. O transporte pode ser HTTPS (token, default) ou SSH (deploy key): no SSH a chave privada
// é selada em repouso e materializada 0600 no boot; a pública vira uma Deploy key no repo.
export const FORGES: Record<string, { logo: string; label: string; hint: string }> = {
  github: { logo: 'https://cdn.simpleicons.org/github/white', label: 'GitHub', hint: 'PRs/CI no GitHub (padrão).' },
  gitlab: { logo: 'https://cdn.simpleicons.org/gitlab', label: 'GitLab', hint: 'Merge requests + pipelines no GitLab.' },
}
// ordem fixa: sempre-ativo primeiro, depois o roadmap.
const FORGE_ORDER = ['github', 'gitlab']

function label(slug: string): string {
  return FORGES[slug]?.label ?? slug
}

export function ForgeControl() {
  const [state, setState] = useState<ForgeState | null>(null)
  const [transport, setTransport] = useState<'https' | 'ssh'>('https')
  const [token, setToken] = useState('')
  const [publicKey, setPublicKey] = useState('')
  const [privateKey, setPrivateKey] = useState('') // chave colada pelo operador (opcional)
  const [showPaste, setShowPaste] = useState(false)
  const [copied, setCopied] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [busy, setBusy] = useState(false)
  const confirm = useConfirm()
  const toast = useToast()

  useEffect(() => {
    getForge()
      .then((s) => {
        setState(s)
        setTransport(s.transport === 'ssh' ? 'ssh' : 'https')
        setPublicKey(s.ssh_public_key)
      })
      .catch(() => setState(null))
  }, [])

  // salva o seletor + a credencial num único PUT /forge. `next` = o forge salvo (default = o atual).
  async function save(next?: string) {
    if (!state || busy) return
    const value = next ?? state.saved
    if (next && !state.configured.includes(next)) return // sem credencial: não troca o seletor
    const prev = state
    const savedCred = !!token.trim() || !!privateKey.trim() // veio token/chave nova neste save?
    setBusy(true)
    try {
      const res = await setForge({
        value,
        token: token.trim() || undefined, // em branco = mantém o token atual
        transport,
        ssh_private_key: privateKey.trim() || undefined, // só se o operador colou a própria chave
      })
      setState(res)
      setTransport(res.transport === 'ssh' ? 'ssh' : 'https')
      setPublicKey(res.ssh_public_key)
      setToken('') // nunca retém o segredo no estado após salvar
      setPrivateKey('')
      setShowPaste(false)
      // feedback claro: distingue "credencial salva" (o que o usuário acabou de colar) de só trocar
      // o seletor. Credencial salva confirma na hora; mudança de forge avisa que exige restart.
      if (savedCred && !res.pending_restart) toast('Credencial do GitHub salva ✓', 'success')
      else if (res.pending_restart)
        toast(`Code forge salvo: ${label(value)} — aplica no próximo restart.`, 'warning')
      else toast(`Code forge: ${label(value)}.`, 'success')
    } catch (e) {
      setState(prev)
      toast(e instanceof Error ? e.message : 'Erro ao salvar o code forge (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  async function copyPublicKey() {
    try {
      await navigator.clipboard?.writeText(publicKey)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      setCopied(false)
    }
  }

  async function doKeygen() {
    if (generating) return
    setGenerating(true)
    try {
      const res = await genSshKey()
      setPublicKey(res.public_key)
      setPrivateKey('') // a nova chave já está no backend; não precisamos colar nada
      // reflete no state p/ o GET local (ssh_key_set/pending não mudam até salvar o transporte).
      if (state) setState({ ...state, ssh_key_set: true, ssh_public_key: res.public_key })
      toast('Chave SSH gerada — cadastre a pública como Deploy key.', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao gerar a chave SSH.', 'error')
    } finally {
      setGenerating(false)
    }
  }

  function askKeygen() {
    // regenerar INVALIDA a chave antiga (as deploy keys cadastradas param de funcionar).
    if (publicKey) {
      confirm.ask(() => void doKeygen())
    } else {
      void doKeygen()
    }
  }

  return (
    <Card>
      <CardTitle>Code forge</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Onde os <b>PRs/CI/git</b> do fleet vivem. A mudança <b>vale no próximo restart</b> (o daemon
        escolhe o forge no boot). No <b>GitHub</b> (padrão), os PRs e os checks de CI ficam no GitHub.
        No <b>GitLab</b>, viram <b>merge requests</b> e <b>pipelines</b> — só fica selecionável depois
        que você configura o token e reinicia. A <b>origem da ISSUE é separada</b> (card{' '}
        <b>Origem das issues</b>): dá pra ter a issue no Jira e os PRs no GitLab.
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {FORGE_ORDER.map((slug) => {
          const p = FORGES[slug]
          const on = state?.saved === slug
          // SELECIONÁVEL sse está em `configured` (github sempre; gitlab só com credencial).
          const enabled = state?.configured.includes(slug) ?? false
          if (!enabled) {
            // sem credencial: nunca clicável, nunca aria-pressed; badge "falta credencial" legível.
            return (
              <button
                key={slug}
                type="button"
                disabled
                title="Configure as credenciais deste forge e reinicie para habilitar."
                aria-label={`${p.label} — falta credencial, configure para habilitar.`}
                className="flex cursor-not-allowed flex-col items-center gap-1 rounded-lg border border-border p-3 text-center opacity-50"
              >
                <span className="rounded bg-background px-1 text-[9px] uppercase tracking-wide text-muted">
                  falta credencial
                </span>
                <BrandLogo src={p.logo} label={p.label} className="h-6 w-6" />
                <span className="text-sm font-medium text-foreground">{p.label}</span>
              </button>
            )
          }
          return (
            <button
              key={slug}
              type="button"
              disabled={busy}
              onClick={() => void save(slug)}
              aria-pressed={on}
              className={
                'flex flex-col items-center gap-1 rounded-lg border p-3 text-center transition ' +
                (on
                  ? 'border-accent bg-accent/10'
                  : 'border-border hover:border-border/70 hover:bg-background/60') +
                (busy ? ' opacity-60' : '')
              }
            >
              <BrandLogo src={p.logo} label={p.label} className="h-6 w-6" />
              <span className={'text-sm font-medium ' + (on ? 'text-accent' : 'text-foreground')}>
                {p.label}
                {on && state?.pending_restart && (
                  <span className="text-warning"> · exige restart</span>
                )}
              </span>
              <span className="text-[11px] text-muted">{p.hint}</span>
            </button>
          )
        })}
      </div>

      {/* credencial git do forge: transporte HTTPS (token) × SSH (deploy key) — #455 */}
      <div className="mt-3 border-t border-border pt-3">
        {/* status persistente da credencial: deixa claro se já está "conectado" (token/chave def.) */}
        {(() => {
          const connected = transport === 'ssh' ? state?.ssh_key_set : state?.token_set
          const credLabel = transport === 'ssh' ? 'chave SSH' : 'token do GitHub'
          return (
            <p className={'mb-2 text-xs font-medium ' + (connected ? 'text-success' : 'text-muted')}>
              {connected
                ? `✓ Conectado — ${credLabel} definido`
                : `○ Sem credencial — informe o ${credLabel} abaixo`}
            </p>
          )
        })()}
        <p className="mb-2 text-xs font-medium text-foreground">Transporte git (clone/push)</p>
        {/* toggle segmentado https × ssh */}
        <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label="Transporte git">
          {(
            [
              ['https', 'HTTPS (token)', 'Autentica com um Personal Access Token (padrão).'],
              ['ssh', 'SSH (deploy key)', 'Autentica com uma chave SSH cadastrada como Deploy key.'],
            ] as const
          ).map(([value, title, hint]) => {
            const on = transport === value
            return (
              <button
                key={value}
                type="button"
                onClick={() => setTransport(value)}
                aria-pressed={on}
                className={
                  'flex flex-col items-start gap-0.5 rounded-lg border p-2.5 text-left transition ' +
                  (on
                    ? 'border-accent bg-accent/10'
                    : 'border-border hover:border-border/70 hover:bg-background/60')
                }
              >
                <span className={'text-sm font-medium ' + (on ? 'text-accent' : 'text-foreground')}>
                  {title}
                </span>
                <span className="text-[11px] text-muted">{hint}</span>
              </button>
            )
          })}
        </div>

        {transport === 'https' ? (
          <div className="mt-3">
            <Field
              label="Token do GitHub (PAT)"
              hint={state?.token_set ? '✓ definido (em branco = mantém o atual)' : undefined}
            >
              <Input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="cole o token (em branco = mantém o atual)"
                autoComplete="off"
              />
            </Field>
          </div>
        ) : (
          <div className="mt-3 flex flex-col gap-2">
            {publicKey ? (
              <>
                <p className="text-[11px] text-muted">
                  Adicione esta chave como <b>Deploy key</b> (com acesso de <b>escrita</b>) no repo,
                  ou como <b>SSH key</b> na sua conta do GitHub.
                </p>
                <textarea
                  readOnly
                  value={publicKey}
                  aria-label="Chave SSH pública"
                  rows={3}
                  className="w-full resize-none rounded-lg border border-border bg-background px-2 py-1.5 font-mono text-[11px] text-foreground"
                />
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void copyPublicKey()}
                    className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25"
                  >
                    {copied ? 'chave copiada ✓' : 'Copiar chave pública'}
                  </button>
                  <Button type="button" variant="ghost" size="sm" onClick={askKeygen} disabled={generating}>
                    {generating ? 'gerando…' : 'Gerar nova chave SSH'}
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="text-[11px] text-muted">
                  Nenhuma chave SSH ainda. Gere uma aqui e cadastre a pública como <b>Deploy key</b>{' '}
                  (com escrita) no repo.
                </p>
                <div>
                  <Button type="button" onClick={askKeygen} disabled={generating}>
                    {generating ? 'gerando…' : 'Gerar nova chave SSH'}
                  </Button>
                </div>
              </>
            )}

            {/* opcional: colar a própria chave privada em vez de gerar */}
            <button
              type="button"
              onClick={() => setShowPaste((v) => !v)}
              className="self-start text-[11px] text-muted hover:text-foreground"
            >
              {showPaste ? '▾ colar chave privada própria' : '▸ colar chave privada própria'}
            </button>
            {showPaste && (
              <textarea
                value={privateKey}
                onChange={(e) => setPrivateKey(e.target.value)}
                aria-label="Chave SSH privada"
                placeholder="-----BEGIN OPENSSH PRIVATE KEY----- …"
                rows={4}
                autoComplete="off"
                className="w-full resize-none rounded-lg border border-border bg-background px-2 py-1.5 font-mono text-[11px] text-foreground"
              />
            )}
          </div>
        )}
      </div>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <Button type="button" onClick={() => void save()} disabled={busy}>
          {busy ? 'salvando…' : 'Salvar credencial'}
        </Button>
        {state?.pending_restart && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-warning">
              Em execução: {label(state.running)} · salvo: {label(state.saved)} · exige restart
            </span>
            <RestartButton />
          </div>
        )}
      </div>

      {state === null && <p className="mt-2 text-xs text-muted">carregando…</p>}

      <ConfirmDialog
        open={confirm.open}
        onOpenChange={confirm.onOpenChange}
        title="Gerar nova chave SSH?"
        description="A chave SSH atual será substituída e a Deploy key cadastrada com ela deixará de funcionar. Você precisará cadastrar a nova chave pública no repo."
        confirmLabel="Gerar nova chave"
        onConfirm={confirm.confirm}
      />
    </Card>
  )
}
