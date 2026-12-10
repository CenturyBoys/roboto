import { useState } from 'react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Icon } from '@/components/ui/icon'
import { NAV, type View } from '@/components/shell/nav'
import { FleetNav } from '@/components/shell/FleetNav'
import { autonomyMeta } from '@/lib/autonomy'
import type { Connection } from '@/lib/connections'
import type { Conversation } from '@/lib/fleet'

export type HealthState = 'ok' | 'setup' | 'down' | 'unknown'

const DOT: Record<HealthState, string> = {
  ok: 'bg-success',
  setup: 'bg-warning',
  down: 'bg-destructive animate-pulse', // vermelho pulsa: puxa o olho pro backend quebrado
  unknown: 'bg-border',
}
const STATUS: Record<HealthState, string> = {
  ok: 'online',
  setup: 'setup',
  down: 'offline',
  unknown: '…',
}

function hostOf(url: string): string {
  if (!url) return 'localhost'
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

function ConnectionItem({
  conn,
  active,
  health,
  autonomy,
  onSelect,
  onRemove,
}: {
  conn: Connection
  active: boolean
  health: HealthState
  autonomy?: string
  onSelect: () => void
  onRemove?: () => void
}) {
  const mode = autonomyMeta(autonomy)
  return (
    <div className="group relative">
      {active && (
        <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />
      )}
      <button
        onClick={onSelect}
        aria-current={active ? 'page' : undefined}
        data-testid={`agent-${conn.id}`}
        className={cn(
          'flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left transition-colors',
          active ? 'bg-background' : 'hover:bg-background/50',
        )}
      >
        <span className={cn('h-2 w-2 shrink-0 rounded-full', DOT[health])} aria-hidden />
        <span
          className={cn(
            'grid h-6 w-6 shrink-0 place-items-center rounded-md border text-xs font-bold',
            active ? 'border-accent bg-accent text-black' : 'border-border bg-background',
          )}
        >
          {(conn.label[0] ?? '?').toUpperCase()}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1">
            <span className="truncate text-sm font-medium">{conn.label}</span>
            {health === 'ok' && (
              <span className="shrink-0 text-xs" title={`Autonomia: ${mode.label} — ${mode.hint}`}>
                {mode.icon}
              </span>
            )}
          </span>
          <span className="block truncate font-mono text-[11px] text-muted">
            {hostOf(conn.url)} · {STATUS[health]}
          </span>
        </span>
      </button>
      {onRemove && (
        <button
          onClick={onRemove}
          aria-label={`remover ${conn.label}`}
          data-testid={`agent-remove-${conn.id}`}
          className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-1 text-muted opacity-0 hover:text-destructive group-hover:opacity-100"
        >
          <Icon name="close" className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  )
}

function NavItem({
  def,
  active,
  badge,
  onClick,
}: {
  def: (typeof NAV)[number]
  active: boolean
  badge?: number
  onClick: () => void
}) {
  // barra-ativa como IRMÃ no wrapper `relative` (mesma técnica do ConnectionItem) — indicador de
  // seleção idêntico nos dois lugares e sem clip do `rounded-lg` do botão. `shrink-0`: itens-raiz
  // (Inbox/Mapa/Config) NÃO encolhem quando a lista da Frota (flex-1) enche (#389 blocker 2).
  return (
    <div className="relative shrink-0">
      {active && (
        <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />
      )}
      <button
        onClick={onClick}
        aria-current={active ? 'page' : undefined}
        data-testid={`nav-${def.view}`}
        className={cn(
          'flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition-colors',
          active
            ? 'bg-background font-medium text-foreground'
            : 'text-muted hover:bg-background/50 hover:text-foreground',
        )}
      >
        <Icon name={def.icon} />
        <span className="flex-1 text-left">{def.label}</span>
        {badge ? (
          <span className="rounded-full bg-accent px-1.5 text-[11px] font-bold text-black">
            {badge}
          </span>
        ) : null}
      </button>
    </div>
  )
}

export function Sidebar({
  connections,
  activeId,
  health,
  autonomy,
  view,
  pendingCount,
  token,
  canInstall,
  convs,
  selectedRun,
  onSwitch,
  onConnect,
  onRemove,
  onNavigate,
  onOpenOverview,
  onOpenConversation,
  onOpenEpic,
  onOpenIssue,
  onSaveToken,
  onInstall,
  className,
}: {
  connections: Connection[]
  activeId: string
  health: Record<string, HealthState>
  autonomy?: Record<string, string>
  view: View
  pendingCount: number
  token: string
  canInstall: boolean
  convs: Conversation[] | null
  selectedRun: number | null
  onSwitch: (id: string) => void
  onConnect: () => void
  onRemove: (id: string) => void
  onNavigate: (v: View) => void
  onOpenOverview: () => void
  onOpenConversation: (runId: number) => void
  onOpenEpic: (n: number) => void
  onOpenIssue: (n: number) => void
  onSaveToken: (t: string) => void
  onInstall: () => void
  className?: string
}) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [tok, setTok] = useState(token)
  const [showTok, setShowTok] = useState(false)
  const [saved, setSaved] = useState(false)

  return (
    <aside className={cn('flex h-full w-[310px] shrink-0 flex-col bg-surface', className)}>
      {/* marca */}
      <div className="flex h-14 items-center gap-2 px-4">
        <span className="text-2xl" style={{ filter: 'drop-shadow(0 0 6px rgba(255,210,30,.5))' }}>
          ⚡
        </span>
        <span className="text-xl font-extrabold tracking-wide">
          Potter <span className="text-sm font-normal text-muted">· torre</span>
        </span>
      </div>

      {/* AGENTES */}
      <div className="flex items-center justify-between px-4 pb-1 pt-3">
        <span className="text-[11px] font-bold uppercase tracking-wider text-muted">Agentes</span>
        <Button variant="ghost" size="sm" onClick={onConnect} data-testid="connect-open">
          <Icon name="plus" className="h-3.5 w-3.5" /> conectar
        </Button>
      </div>
      <div className="flex max-h-[40vh] flex-col gap-0.5 overflow-y-auto px-2">
        {connections.map((c) => (
          <ConnectionItem
            key={c.id}
            conn={c}
            active={c.id === activeId}
            health={health[c.id] ?? 'unknown'}
            autonomy={autonomy?.[c.id]}
            onSelect={() => onSwitch(c.id)}
            onRemove={connections.length > 1 ? () => onRemove(c.id) : undefined}
          />
        ))}
      </div>

      <div className="my-3 border-t border-border" />

      {/* NAV (escopada ao agente ativo): Frota é a seção expansível de CONVERSAS no topo; o resto
          são itens planos. min-h-0 + a lista interna rolável garantem que Inbox/Mapa/Config não
          saiam da tela quando há muitas conversas. */}
      <nav aria-label="Navegação principal" className="flex min-h-0 flex-1 flex-col gap-0.5 px-2">
        <FleetNav
          execsActive={view === 'execs'}
          selectedRun={selectedRun}
          convs={convs}
          onOpenOverview={onOpenOverview}
          onOpenConversation={onOpenConversation}
          onOpenEpic={onOpenEpic}
          onOpenIssue={onOpenIssue}
        />
        {NAV.map((def) => (
          <NavItem
            key={def.view}
            def={def}
            active={view === def.view}
            badge={def.view === 'interactions' ? pendingCount || undefined : undefined}
            onClick={() => onNavigate(def.view)}
          />
        ))}
      </nav>

      {/* footer: settings (token) + instalar */}
      <div className="relative mt-auto border-t border-border p-2">
        <Button
          variant="ghost"
          size="sm"
          className="w-full justify-start text-muted"
          data-testid="settings-toggle"
          onClick={() => setSettingsOpen((o) => !o)}
        >
          <Icon name="gear" /> Configurações
        </Button>
        {settingsOpen && (
          <>
            <div className="fixed inset-0 z-20" onClick={() => setSettingsOpen(false)} />
            <div className="absolute bottom-14 left-2 right-2 z-30 rounded-xl border border-border bg-surface p-3 shadow-xl">
              <label className="text-xs text-muted">Token da conexão ativa</label>
              <div className="relative">
                <input
                  value={tok}
                  onChange={(e) => {
                    setTok(e.target.value)
                    setSaved(false)
                  }}
                  type={showTok ? 'text' : 'password'}
                  placeholder="CONSOLE_TOKEN"
                  className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-2 pr-9 text-sm outline-none focus:border-accent"
                />
                <button
                  type="button"
                  onClick={() => setShowTok((s) => !s)}
                  aria-label={showTok ? 'ocultar token' : 'mostrar token'}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
                >
                  <Icon name="eye" />
                </button>
              </div>
              <div className="mt-2 flex items-center gap-2">
                <Button
                  variant="default"
                  size="sm"
                  onClick={() => {
                    onSaveToken(tok)
                    setSaved(true)
                  }}
                >
                  salvar
                </Button>
                {saved && <span className="text-xs text-success">ok ✓</span>}
                {canInstall && (
                  <Button variant="outline" size="sm" onClick={onInstall}>
                    Instalar app
                  </Button>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    </aside>
  )
}
