import { useEffect, useState } from 'react'
import { getEngine, setEngine, type EngineState } from '@/lib/api'
import { BrandLogo } from './ui/brand-logo'
import { Card, CardTitle } from './ui/card'
import { RestartButton } from './ui/restart-button'
import { useToast } from './ui/toast'

// Motor de execução (ROBOTO_ENGINE): QUAL CLI de código reivindica/roda os runs (impl/refine/correct/
// …). Mesmo padrão dos cards de provedor: a troca PERSISTE no app_config e vale no PRÓXIMO restart
// (o motor em execução é instanciado no boot). `""` = sem motor (runs ficam na fila). Todos os
// motores são selecionáveis (não há gating de credencial aqui — a conta/credencial do motor é
// configurada em "Contas e modelos"). Este mapa é só logo/label/hint.
// `logo` = URL de CDN (não self-hosted); offline/PWA mostra só o fallback (inicial do rótulo).
// Codex usa o logo da OpenAI da simple-icons via jsdelivr (SVG preto) com `invert` → branco no tema
// escuro (a simpleicons CDN não hospeda a OpenAI). "Sem motor" NÃO tem marca: mantém um glifo neutro
// de pausa (não busca logo).
const ENGINES: Record<string, { logo?: string; invert?: boolean; glyph?: string; label: string; hint: string }> = {
  claude_code: { logo: 'https://cdn.simpleicons.org/claude', label: 'Claude Code', hint: 'CLI da Anthropic (padrão).' },
  codex: { logo: 'https://cdn.jsdelivr.net/npm/simple-icons@14/icons/openai.svg', invert: true, label: 'Codex', hint: 'CLI do Codex.' },
  aider: { logo: 'https://aider.chat/assets/icons/apple-touch-icon.png', label: 'Aider', hint: 'CLI do Aider.' },
  '': { glyph: '⏸', label: 'Sem motor', hint: 'Runs ficam na fila (nada roda).' },
}
// ordem fixa: motores primeiro, "sem motor" por último.
const ENGINE_ORDER = ['claude_code', 'codex', 'aider', '']

function label(slug: string): string {
  return ENGINES[slug]?.label ?? (slug || 'Sem motor')
}

export function EngineControl() {
  const [state, setState] = useState<EngineState | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getEngine()
      .then(setState)
      .catch(() => setState(null))
  }, [])

  async function pick(next: string) {
    if (!state || busy) return
    if (next === state.saved) return
    const prev = state
    // otimista: marca o novo como salvo; o restart decide o que de fato roda (running não muda).
    setState({ ...state, saved: next, pending_restart: next !== state.running })
    setBusy(true)
    try {
      const res = await setEngine(next)
      setState(res)
      if (res.pending_restart)
        toast(`Motor salvo: ${label(next)} — aplica no próximo restart.`, 'warning')
      else toast(`Motor de execução: ${label(next)}.`, 'success')
    } catch (e) {
      setState(prev)
      toast(e instanceof Error ? e.message : 'Erro ao trocar o motor (token?).', 'error')
    } finally {
      setBusy(false)
    }
  }

  // só os motores conhecidos (o backend pode devolver "stub" de teste — fora da UI).
  const shown = ENGINE_ORDER.filter((s) => (state?.options ?? ENGINE_ORDER).includes(s))

  return (
    <Card>
      <CardTitle>Motor de execução</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Qual CLI de código <b>reivindica e roda</b> os runs (impl/refine/correção/…). A mudança{' '}
        <b>vale no próximo restart</b> (o motor em execução é instanciado no boot). <b>Sem motor</b> =
        os runs ficam na fila e nada roda — útil p/ só operar o cockpit. A conta/credencial do motor é
        configurada em <b>Contas e modelos</b>.
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {shown.map((slug) => {
          const p = ENGINES[slug]
          const on = state?.saved === slug
          return (
            <button
              key={slug || 'none'}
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
              {p.logo ? (
                <BrandLogo src={p.logo} label={p.label} invert={p.invert} className="h-6 w-6" />
              ) : (
                // "Sem motor": glifo neutro (não é marca) — pausa, mesmo footprint ~24px
                <span className="grid h-6 w-6 place-items-center text-2xl leading-none text-muted">{p.glyph}</span>
              )}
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
