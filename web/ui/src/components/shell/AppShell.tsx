import { useCallback, useEffect, useState } from 'react'
import { getHealth, listInteractions, probeHealth, setToken } from '@/lib/api'
import {
  getActiveConnection,
  listConnections,
  removeConnection,
  setActiveConnection,
  type Connection,
} from '@/lib/connections'
import { useConversations } from '@/lib/use-conversations'
import { useInstallPrompt } from '@/lib/use-install-prompt'
import { BOARD_TILE } from '@/lib/boardTile'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { RestartButton } from '@/components/ui/restart-button'
import { Icon } from '@/components/ui/icon'
import { Setup } from '@/components/Setup'
import { ConnectDialog } from '@/components/shell/ConnectDialog'
import { ContextBar } from '@/components/shell/ContextBar'
import { Sidebar, type HealthState } from '@/components/shell/Sidebar'
import { ViewRouter } from '@/components/shell/ViewRouter'
import { MOBILE_TABS, NAV, type View } from '@/components/shell/nav'

type Mode = 'loading' | 'setup' | 'running'

// Casca da torre de controle (incremento 1): sidebar de AGENTES + nav + footer, context bar e o
// ViewRouter (views reusadas sem mudança). Multi-backend via `connections.ts`. Layout segue o spec
// de UX: sidebar 260px fixa em lg+, gaveta off-canvas < lg, tab bar inferior no celular.
export function AppShell() {
  const [connections, setConnections] = useState<Connection[]>(() => listConnections())
  const [activeId, setActiveId] = useState<string>(() => getActiveConnection().id)
  const [health, setHealth] = useState<Record<string, HealthState>>({})
  const [autonomy, setAutonomy] = useState<Record<string, string>>({}) // modo por agente (sidebar)
  const [view, setView] = useState<View>('home') // abre na home (boas-vindas), não na Frota (#389)
  const [selected, setSelected] = useState<number | null>(null)
  const [selectedIssue, setSelectedIssue] = useState<number | null>(null)
  const [selectedEpic, setSelectedEpic] = useState<number | null>(null)
  const [auto, setAuto] = useState<boolean>(() => localStorage.getItem('rt_auto') !== '0')
  const [mode, setMode] = useState<Mode>('loading')
  const [engine, setEngine] = useState<string | null>(null) // '' = sem motor (#277)
  const [pending, setPending] = useState(0)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [canInstall, install] = useInstallPrompt()
  // conversas da Frota: buscadas UMA vez aqui e passadas às DUAS instâncias do Sidebar (rail +
  // gaveta) — assim a gaveta abre já populada (não "carregando…", #389 blocker 1). SWR no hook.
  const { convs } = useConversations(auto)

  const active = connections.find((c) => c.id === activeId) ?? connections[0]

  // /healthz do backend ATIVO: modo setup/running + motor. Re-roda ao trocar de agente.
  useEffect(() => {
    getHealth()
      .then((h) => {
        setMode(h.mode)
        setEngine(h.engine ?? null)
      })
      .catch(() => setMode('running'))
  }, [activeId])

  // sonda a saúde de TODAS as conexões (pontos do sidebar): no mount, ao mudar a lista e a cada 30s.
  const probeAll = useCallback(async (conns: Connection[]) => {
    const pares = await Promise.all(
      conns.map(async (c): Promise<[string, HealthState, string]> => {
        try {
          const h = await probeHealth(c)
          return [c.id, h.mode === 'setup' ? 'setup' : 'ok', h.autonomy ?? 'free']
        } catch {
          return [c.id, 'down', '']
        }
      }),
    )
    setHealth(Object.fromEntries(pares.map((p) => [p[0], p[1]])))
    setAutonomy(Object.fromEntries(pares.map((p) => [p[0], p[2]])))
  }, [])

  useEffect(() => {
    void probeAll(connections)
    const t = setInterval(() => void probeAll(connections), 30_000)
    return () => clearInterval(t)
  }, [connections, probeAll])

  // badge de pendências (Interações) do agente ativo — poll leve; tolera backend sem o campo.
  useEffect(() => {
    if (mode !== 'running') return
    let vivo = true
    const tick = () =>
      listInteractions()
        .then((r) => vivo && setPending(r.interactions?.length ?? 0))
        .catch(() => vivo && setPending(0))
    tick()
    const t = setInterval(tick, 8_000)
    return () => {
      vivo = false
      clearInterval(t)
    }
  }, [mode, activeId])

  useEffect(() => {
    localStorage.setItem('rt_auto', auto ? '1' : '0')
  }, [auto])

  function go(v: View) {
    setSelected(null)
    setSelectedIssue(null)
    setView(v)
    setDrawerOpen(false)
  }
  function switchAgent(id: string) {
    setActiveConnection(id)
    setActiveId(id)
    setSelected(null)
    setSelectedIssue(null)
    setMode('loading')
    setDrawerOpen(false)
  }
  function onConnected(c: Connection) {
    const conns = listConnections()
    setConnections(conns)
    setActiveId(c.id)
    setSelected(null)
    setSelectedIssue(null)
    setMode('loading')
    void probeAll(conns)
  }
  function onRemove(id: string) {
    removeConnection(id)
    const conns = listConnections()
    setConnections(conns)
    setActiveId(getActiveConnection().id)
  }
  function onSaveToken(t: string) {
    setToken(t) // altera o token da conexão ativa
    setConnections(listConnections())
    void probeAll(listConnections())
  }

  // abre uma conversa (thread) da Frota direto do rail; no mobile, fecha a gaveta (cara de chat).
  const openConversation = (runId: number) => {
    setSelectedIssue(null)
    setView('execs')
    setSelected(runId)
    setDrawerOpen(false)
  }
  const openOverview = () => {
    setSelectedIssue(null)
    setView('execs')
    setSelected(null)
    setDrawerOpen(false)
  }
  const openEpic = (n: number) => {
    setSelectedEpic(n)
    setView('epic')
    setDrawerOpen(false)
  }
  // filha de épico ainda SEM run (sem thread): clicar abre o refino da issue p/ você despachar.
  const openIssue = (n: number) => {
    setSelected(null)
    setSelectedIssue(n)
    setView('issues')
    setDrawerOpen(false)
  }

  const sidebar = (closeOnNav: boolean) => (
    <Sidebar
      connections={connections}
      activeId={activeId}
      health={health}
      autonomy={autonomy}
      view={view}
      pendingCount={pending}
      token={active?.token ?? ''}
      canInstall={canInstall}
      convs={convs}
      selectedRun={selected}
      onSwitch={switchAgent}
      onConnect={() => {
        setDialogOpen(true)
        if (closeOnNav) setDrawerOpen(false)
      }}
      onRemove={onRemove}
      onNavigate={go}
      onOpenOverview={openOverview}
      onOpenConversation={openConversation}
      onOpenEpic={openEpic}
      onOpenIssue={openIssue}
      onSaveToken={onSaveToken}
      onInstall={install}
    />
  )

  return (
    <div className="flex h-screen overflow-hidden">
      {/* skip-nav (a11y): 1º Tab pula direto pro conteúdo; só visível quando focado por teclado */}
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-lg focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:ring-2 focus:ring-ring"
      >
        Ir para o conteúdo
      </a>
      {/* sidebar persistente (lg+) */}
      <div className="hidden border-r border-border lg:block">{sidebar(false)}</div>

      {/* gaveta off-canvas (< lg) */}
      {drawerOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/60" onClick={() => setDrawerOpen(false)} />
          <div className="absolute left-0 top-0 h-full border-r border-border shadow-xl">
            {sidebar(true)}
          </div>
        </div>
      )}

      {/* painel principal — fundo ÚNICO de todas as telas: o tile "torre de controle" (radar/
          constelação) atrás de setup/config/chat/monitor; cards e bolhas ficam sobre superfície opaca */}
      <div
        className="flex min-w-0 flex-1 flex-col"
        style={{ backgroundImage: BOARD_TILE, backgroundRepeat: 'repeat' }}
      >
        {/* no celular, fora do modo running a ContextBar não monta — mas o hambúrguer PRECISA existir
            (senão não dá pra trocar de agente / conectar num backend em setup/loading). */}
        {mode !== 'running' && (
          <div className="flex h-12 shrink-0 items-center gap-2 border-b border-border px-4 lg:hidden">
            <Button
              variant="ghost"
              size="icon"
              aria-label="abrir menu"
              data-testid="open-menu"
              onClick={() => setDrawerOpen(true)}
            >
              <Icon name="menu" />
            </Button>
            <span className="text-sm font-medium">{active?.label ?? 'Potter'}</span>
          </div>
        )}

        {mode === 'loading' && (
          // splash de boot (#389): tela limpa (logo + nome em cinza) no fundo escuro — nada de
          // shell meio-renderizado/"carregando…" cru enquanto os primeiros dados chegam.
          <main className="flex flex-1 flex-col items-center justify-center gap-3 text-muted">
            <span className="text-4xl opacity-70" style={{ filter: 'drop-shadow(0 0 8px rgba(255,210,30,.35))' }}>
              ⚡
            </span>
            <span className="text-lg font-semibold tracking-wide text-muted">Potter</span>
            <span className="h-1 w-24 overflow-hidden rounded-full bg-border">
              <span className="block h-full w-1/2 animate-pulse rounded-full bg-muted" />
            </span>
          </main>
        )}

        {mode === 'setup' && active && (
          <main className="overflow-y-auto p-5">
            <Setup token={active.token} onReady={() => window.location.reload()} />
          </main>
        )}

        {mode === 'running' && active && (
          <>
            <ContextBar
              conn={active}
              health={health[activeId] ?? 'unknown'}
              auto={auto}
              onToggleAuto={() => setAuto((a) => !a)}
              onOpenMenu={() => setDrawerOpen(true)}
            />
            <main id="main-content" className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-5 pb-20 sm:px-6 lg:pb-5">
              {/* wrapper estica em altura (flex-1) p/ telas "cheias" (ex.: a Thread) preencherem o
                  main; telas de lista crescem naturalmente e o main rola. LARGURA TOTAL (torre de
                  controle): sem cap central — a Thread ocupa a largura do main (as mensagens têm seu
                  próprio miolo de leitura 72ch por dentro). */}
              <div className="flex w-full min-h-0 flex-1 flex-col">
                {/* h1 acessível da página (a11y: toda página precisa de um <h1>); as telas usam h2+ */}
                <h1 className="sr-only">Cockpit da frota</h1>
                {engine === '' && (
                  <div
                    data-testid="no-engine-banner"
                    className="mb-4 flex flex-col gap-2 rounded-lg border border-accent/60 bg-accent/10 px-3 py-2 text-sm text-accent sm:flex-row sm:items-center sm:justify-between"
                  >
                    <span>
                      ⚠️ Nenhum motor configurado (<code className="font-mono">ROBOTO_ENGINE</code>{' '}
                      vazio) — runs ficam na fila sem processar. Defina{' '}
                      <code className="font-mono">stub</code>,{' '}
                      <code className="font-mono">claude_code</code>,{' '}
                      <code className="font-mono">codex</code> ou{' '}
                      <code className="font-mono">aider</code>. Já escolheu um motor? Reinicie p/
                      aplicar.
                    </span>
                    <RestartButton />
                  </div>
                )}
                <ViewRouter
                  view={view}
                  selected={selected}
                  selectedIssue={selectedIssue}
                  selectedEpic={selectedEpic}
                  auto={auto}
                  setSelected={setSelected}
                  setSelectedIssue={setSelectedIssue}
                  openRunFromIssue={(runId) => {
                    setSelectedIssue(null)
                    setView('execs')
                    setSelected(runId)
                  }}
                  openIssueFromMap={(n) => {
                    setSelectedIssue(n)
                    setView('issues')
                  }}
                  openEpicFromMap={(n) => {
                    setSelectedEpic(n)
                    setView('epic')
                  }}
                  backToMapa={() => {
                    setSelectedEpic(null)
                    setView('mapa')
                  }}
                />
              </div>
            </main>

            {/* tab bar inferior (celular): 4 views de alta frequência; o resto fica na gaveta */}
            <nav aria-label="Navegação por abas" className="fixed bottom-0 left-0 right-0 z-30 flex h-16 border-t border-border bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden">
              {MOBILE_TABS.map((v) => {
                // 'execs' (Frota) não está mais no NAV (virou a seção expansível, #388) — meta fixa.
                const def = NAV.find((n) => n.view === v) ?? { view: v, label: 'Frota', icon: 'execs' as const }
                const on = view === v
                return (
                  <button
                    key={v}
                    // 'Frota' no mobile abre a GAVETA na seção de conversas (a lista vive no rail,
                    // não numa tela cheia) — o resto navega normal. (#388)
                    onClick={() => (v === 'execs' ? setDrawerOpen(true) : go(v))}
                    className={cn(
                      'relative flex flex-1 flex-col items-center justify-center gap-0.5 text-[11px]',
                      on ? 'text-foreground' : 'text-muted',
                    )}
                  >
                    {on && (
                      <span className="absolute left-4 right-4 top-0 h-0.5 rounded bg-accent" aria-hidden />
                    )}
                    <Icon name={def.icon} className="h-5 w-5" />
                    {def.label}
                    {v === 'interactions' && pending > 0 && (
                      <span className="absolute right-[22%] top-2 h-1.5 w-1.5 rounded-full bg-accent" />
                    )}
                  </button>
                )
              })}
            </nav>
          </>
        )}
      </div>

      {dialogOpen && (
        <ConnectDialog onClose={() => setDialogOpen(false)} onConnected={onConnected} />
      )}
    </div>
  )
}
