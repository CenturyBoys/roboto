import { useEffect, useState } from 'react'
import { getIssueProvider, setIssueProvider, type IssueProviderState } from '@/lib/api'
import { BrandLogo } from './ui/brand-logo'
import { Card, CardTitle } from './ui/card'
import { RestartButton } from './ui/restart-button'
import { useToast } from './ui/toast'

// Origem das issues (trilha P): onde as issues do fleet vivem — GitHub (padrão) × Nativa (Postgres +
// espelho versionado) × SaaS (Jira/Monday/Trello). Troca ao vivo PERSISTE no app_config e vale no
// PRÓXIMO restart (o daemon escolhe a origem no boot) — não troca a origem em execução. Os PRs
// continuam SEMPRE no GitHub: origem da issue e Pull Request são coisas separadas.
// `enabled` NÃO é estático: um backend é SELECIONÁVEL sse está em `state.configured` (github/native
// sempre; cada SaaS só quando as credenciais estão configuradas). Este mapa é só logo/label/hint.
// `logo` = URL de CDN (não self-hosted); offline/PWA mostra só o fallback (inicial do rótulo). GitHub
// usa a variante branca (ícone preto some no tema escuro). Nativa = logo do Postgres (native =
// Postgres + espelho). Monday vem da VectorLogoZone (não está na simpleicons CDN).
export const ISSUE_PROVIDERS: Record<string, { logo: string; label: string; hint: string }> = {
  github: { logo: 'https://cdn.simpleicons.org/github/white', label: 'GitHub', hint: 'Issues no GitHub (padrão).' },
  native: { logo: 'https://cdn.simpleicons.org/postgresql', label: 'Nativa', hint: 'Postgres + espelho em .roboto/issues.' },
  jira: { logo: 'https://cdn.simpleicons.org/jira', label: 'Jira', hint: 'Issues no Jira.' },
  monday: { logo: 'https://www.vectorlogo.zone/logos/monday/monday-icon.svg', label: 'Monday', hint: 'Items no Monday.' },
  trello: { logo: 'https://cdn.simpleicons.org/trello', label: 'Trello', hint: 'Cards no Trello.' },
}
// ordem fixa: sempre-ativos primeiro, depois o roadmap SaaS.
const ISSUE_PROVIDER_ORDER = ['github', 'native', 'jira', 'monday', 'trello']

function label(slug: string): string {
  return ISSUE_PROVIDERS[slug]?.label ?? slug
}

export function IssueProviderControl() {
  const [state, setState] = useState<IssueProviderState | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getIssueProvider()
      .then(setState)
      .catch(() => setState(null))
  }, [])

  async function pick(next: string) {
    if (!state || busy) return
    if (!state.configured.includes(next)) return // sem credencial: botão disabled, não troca
    if (next === state.saved) return
    const prev = state
    // otimista: marca o novo como salvo; o restart decide o que de fato roda (running não muda).
    setState({ ...state, saved: next, pending_restart: next !== state.running })
    setBusy(true)
    try {
      const res = await setIssueProvider(next)
      setState(res)
      if (res.pending_restart)
        toast(`Origem das issues salva: ${label(next)} — aplica no próximo restart.`, 'warning')
      else toast(`Origem das issues: ${label(next)}.`, 'success')
    } catch (e) {
      setState(prev)
      toast(
        e instanceof Error ? e.message : 'Erro ao trocar a origem das issues (token?).',
        'error',
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Origem das issues</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Onde as issues do fleet vivem. A mudança <b>vale no próximo restart</b> (o daemon escolhe a
        origem no boot). No <b>GitHub</b> (padrão), tudo fica no repositório do GitHub. Na origem{' '}
        <b>Nativa</b>, as issues ficam no nosso Postgres e são espelhadas como markdown versionado em{' '}
        <code>.roboto/issues/</code> — roda <b>sem conta externa</b> (demo / on-prem). Os SaaS{' '}
        (<b>Jira</b>/<b>Monday</b>/<b>Trello</b>) só ficam selecionáveis depois que você configura as
        credenciais e reinicia. Em qualquer modo, os <b>PRs continuam no GitHub</b> — origem da issue
        e Pull Request são coisas separadas.
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {ISSUE_PROVIDER_ORDER.map((slug) => {
          const p = ISSUE_PROVIDERS[slug]
          const on = state?.saved === slug
          // SELECIONÁVEL sse está em `configured` (github/native sempre; SaaS só com credencial).
          const enabled = state?.configured.includes(slug) ?? false
          if (!enabled) {
            // sem credencial: nunca clicável, nunca aria-pressed; badge "falta credencial" legível.
            return (
              <button
                key={slug}
                type="button"
                disabled
                title="Configure as credenciais desta origem e reinicie para habilitar."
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
              onClick={() => void pick(slug)}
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
      {state?.pending_restart && (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-xs text-warning">
            Em execução: {label(state.running)} · salvo: {label(state.saved)} · exige restart
          </p>
          <RestartButton />
        </div>
      )}
      {state === null && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
  )
}
