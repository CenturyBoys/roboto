import { useEffect, useState } from 'react'
import { getRepos, setRepos, type ReposState } from '@/lib/api'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { Field } from './ui/field'
import { Input } from './ui/input'
import { RestartButton } from './ui/restart-button'
import { useToast } from './ui/toast'

// Repositórios do fleet (#455): QUAIS repos o fleet acompanha (poll/refino/PRs) + a credencial git
// do forge (token HTTPS). A mudança PERSISTE no app_config e vale no PRÓXIMO restart (o daemon lê os
// repos no boot). PART 1 = HTTPS/token; SSH (deploy key) é um próximo corte (só a dica fica na UI).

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
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getRepos()
      .then((s) => {
        setState(s)
        setReposList(s.repos)
        setDefaultRepo(s.default)
      })
      .catch(() => setState(null))
  }, [])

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
      })
      setState(res)
      setReposList(res.repos)
      setDefaultRepo(res.default)
      setToken('') // nunca retém o segredo no estado após salvar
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

      {/* credencial git do forge (token HTTPS) — PART 1 */}
      <div className="mt-3 border-t border-border pt-3">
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
        <p className="mt-1 text-[11px] text-muted">SSH (deploy key): em breve.</p>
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
    </Card>
  )
}
