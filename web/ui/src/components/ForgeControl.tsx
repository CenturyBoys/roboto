import { useEffect, useState } from 'react'
import { getForge, setForge, type ForgeState } from '@/lib/api'
import { BrandLogo } from './ui/brand-logo'
import { Card, CardTitle } from './ui/card'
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
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getForge()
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
      const res = await setForge(next)
      setState(res)
      if (res.pending_restart)
        toast(`Code forge salvo: ${label(next)} — aplica no próximo restart.`, 'warning')
      else toast(`Code forge: ${label(next)}.`, 'success')
    } catch (e) {
      setState(prev)
      toast(e instanceof Error ? e.message : 'Erro ao trocar o code forge (token?).', 'error')
    } finally {
      setBusy(false)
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
