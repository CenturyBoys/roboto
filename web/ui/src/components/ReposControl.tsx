import { useEffect, useState } from 'react'
import { genSshKey, getRepos, setRepos, type ReposState } from '@/lib/api'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { ConfirmDialog, useConfirm } from './ui/confirm-dialog'
import { Field } from './ui/field'
import { Input } from './ui/input'
import { RestartButton } from './ui/restart-button'
import { useToast } from './ui/toast'

// Repositórios do fleet (#455): QUAIS repos o fleet acompanha (poll/refino/PRs) + a credencial git
// do forge. A mudança PERSISTE no app_config e vale no PRÓXIMO restart (o daemon lê os repos no
// boot). O transporte pode ser HTTPS (token, default) ou SSH (deploy key — PART 2): no SSH a chave
// privada é selada em repouso e materializada 0600 no boot; a pública vira uma Deploy key no repo.

// Normalização LEVE no cliente (o backend faz a autoritativa ao salvar via normalize_repo): trim,
// tira .git do fim e barras sobrando. Mantém a URL inteira — só a borda. Vazio → vazio.
function lightNormalize(origin: string): string {
  let s = origin.trim().replace(/\/+$/, '')
  if (s.endsWith('.git')) s = s.slice(0, -'.git'.length)
  return s.replace(/\/+$/, '')
}

export function ReposControl() {
  const [state, setState] = useState<ReposState | null>(null)
  const [repos, setReposList] = useState<string[]>([])
  const [defaultRepo, setDefaultRepo] = useState('')
  const [draft, setDraft] = useState('')
  const [token, setToken] = useState('')
  const [transport, setTransport] = useState<'https' | 'ssh'>('https')
  const [publicKey, setPublicKey] = useState('')
  const [privateKey, setPrivateKey] = useState('') // chave colada pelo operador (opcional)
  const [showPaste, setShowPaste] = useState(false)
  const [copied, setCopied] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [busy, setBusy] = useState(false)
  const confirm = useConfirm()
  const toast = useToast()

  useEffect(() => {
    getRepos()
      .then((s) => {
        setState(s)
        setReposList(s.repos)
        setDefaultRepo(s.default)
        setTransport(s.transport === 'ssh' ? 'ssh' : 'https')
        setPublicKey(s.ssh_public_key)
      })
      .catch(() => setState(null))
  }, [])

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

  function addRepo() {
    const next = lightNormalize(draft)
    if (!next) return
    if (repos.includes(next)) {
      setDraft('')
      return // dedupe: já está na lista
    }
    const updated = [...repos, next]
    setReposList(updated)
    if (!defaultRepo) setDefaultRepo(next) // 1º repo vira o padrão por conveniência
    setDraft('')
  }

  function removeRepo(repo: string) {
    const updated = repos.filter((r) => r !== repo)
    setReposList(updated)
    if (defaultRepo === repo) setDefaultRepo(updated[0] ?? '') // reaponta o padrão se removeu-o
  }

  async function save() {
    if (busy) return
    // validação client-side antes de ir ao backend (ele revalida e normaliza de verdade).
    if (repos.length === 0) {
      toast('Adicione ao menos 1 repositório.', 'error')
      return
    }
    if (!defaultRepo || !repos.includes(defaultRepo)) {
      toast('Marque um repositório como padrão (★).', 'error')
      return
    }
    setBusy(true)
    try {
      const res = await setRepos({
        repos,
        default: defaultRepo,
        token: token.trim() || undefined, // em branco = mantém o token atual
        transport,
        ssh_private_key: privateKey.trim() || undefined, // só se o operador colou a própria chave
      })
      setState(res)
      setReposList(res.repos)
      setDefaultRepo(res.default)
      setTransport(res.transport === 'ssh' ? 'ssh' : 'https')
      setPublicKey(res.ssh_public_key)
      setToken('') // nunca retém o segredo no estado após salvar
      setPrivateKey('')
      setShowPaste(false)
      if (res.pending_restart)
        toast('Repositórios salvos — aplica no próximo restart.', 'warning')
      else toast('Repositórios salvos.', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao salvar os repositórios.', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Repositórios do fleet</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Quais repositórios o fleet acompanha (poll, refino, PRs). Adicione pela origin (URL do repo
        ou owner/nome); pode adicionar vários. Vale no próximo restart.
      </p>

      {/* adicionar repo por origin */}
      <div className="mb-3 flex gap-2">
        <Input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              addRepo()
            }
          }}
          placeholder="cole a origin: https://github.com/owner/repo ou owner/repo"
          aria-label="Origin do repositório"
        />
        <Button type="button" onClick={addRepo} disabled={!draft.trim()}>
          Adicionar
        </Button>
      </div>

      {/* lista de repos: cada linha com ★ padrão + remover */}
      <ul className="flex flex-col gap-1" aria-label="Repositórios">
        {repos.length === 0 && (
          <li className="text-xs text-muted">Nenhum repositório — adicione ao menos 1.</li>
        )}
        {repos.map((repo) => {
          const isDefault = repo === defaultRepo
          return (
            <li
              key={repo}
              className="flex items-center justify-between gap-2 rounded-lg border border-border px-2.5 py-1.5"
            >
              <span className="truncate font-mono text-sm text-foreground">{repo}</span>
              <div className="flex shrink-0 items-center gap-1">
                <button
                  type="button"
                  onClick={() => setDefaultRepo(repo)}
                  aria-pressed={isDefault}
                  aria-label={`Marcar ${repo} como padrão`}
                  title="Marcar como repositório padrão"
                  className={
                    'rounded px-1.5 text-sm ' +
                    (isDefault ? 'text-accent' : 'text-muted hover:text-foreground')
                  }
                >
                  {isDefault ? '★ padrão' : '☆'}
                </button>
                <button
                  type="button"
                  onClick={() => removeRepo(repo)}
                  aria-label={`Remover ${repo}`}
                  title="Remover repositório"
                  className="rounded px-1.5 text-sm text-muted hover:text-destructive"
                >
                  ✕
                </button>
              </div>
            </li>
          )
        })}
      </ul>

      {/* credencial git do forge: transporte HTTPS (token) × SSH (deploy key) — PART 2 */}
      <div className="mt-3 border-t border-border pt-3">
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
          {busy ? 'salvando…' : 'Salvar'}
        </Button>
        {state?.pending_restart && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-warning">· exige restart</span>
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
