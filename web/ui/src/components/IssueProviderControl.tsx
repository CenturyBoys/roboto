import { useEffect, useState } from 'react'
import { getIssueProvider, setIssueProvider, type IssueProviderState } from '@/lib/api'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Origem das issues (trilha P): onde as issues do fleet vivem — GitHub (padrão) × Nativa (Postgres +
// espelho versionado), com os SaaS (Jira/Monday/Trello) no roadmap. Troca ao vivo PERSISTE no
// app_config e vale no PRÓXIMO restart (o daemon escolhe a origem no boot) — não troca a origem em
// execução. Os PRs continuam SEMPRE no GitHub: origem da issue e Pull Request são coisas separadas.
const ISSUE_PROVIDERS: Record<
  string,
  { icon: string; label: string; hint: string; enabled: boolean }
> = {
  github: { icon: '🐙', label: 'GitHub', hint: 'Issues no GitHub (padrão).', enabled: true },
  native: { icon: '🗂️', label: 'Nativa', hint: 'Postgres + espelho em .roboto/issues.', enabled: true },
  jira: { icon: '🟦', label: 'Jira', hint: '', enabled: false },
  monday: { icon: '🟥', label: 'Monday', hint: '', enabled: false },
  trello: { icon: '🟩', label: 'Trello', hint: '', enabled: false },
}
// ordem fixa: ativos primeiro, depois o roadmap.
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
    if (!ISSUE_PROVIDERS[next]?.enabled) return // SaaS: botão disabled, não troca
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
        <code>.roboto/issues/</code> — roda <b>sem conta externa</b> (demo / on-prem). Em qualquer
        modo, os <b>PRs continuam no GitHub</b> — origem da issue e Pull Request são coisas separadas.
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {ISSUE_PROVIDER_ORDER.map((slug) => {
          const p = ISSUE_PROVIDERS[slug]
          const on = state?.saved === slug
          if (!p.enabled) {
            // SaaS: nunca clicável, nunca aria-pressed; badge "em breve" visível e legível.
            return (
              <button
                key={slug}
                type="button"
                disabled
                title="Em breve — adaptador pronto, falta o cliente de API."
                aria-label={`${p.label} — em breve, ainda não disponível.`}
                className="flex cursor-not-allowed flex-col items-center gap-1 rounded-lg border border-border p-3 text-center opacity-50"
              >
                <span className="rounded bg-background px-1 text-[9px] uppercase tracking-wide text-muted">
                  em breve
                </span>
                <span className="text-2xl leading-none">{p.icon}</span>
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
              <span className="text-2xl leading-none">{p.icon}</span>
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
        <p className="mt-2 text-xs text-warning">
          Em execução: {label(state.running)} · salvo: {label(state.saved)} · exige restart
        </p>
      )}
      {state === null && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
  )
}
