import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Icon } from '@/components/ui/icon'
import type { Connection } from '@/lib/connections'
import type { HealthState } from '@/components/shell/Sidebar'

const DOT: Record<HealthState, string> = {
  ok: 'bg-success',
  setup: 'bg-warning',
  down: 'bg-destructive',
  unknown: 'bg-border',
}

function hostOf(url: string): string {
  if (!url) return 'localhost'
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

// Sub-header do painel principal: diz QUAL agente você está dirigindo (âncora redundante ao sidebar)
// e traz o auto-refresh pra junto do conteúdo que ele atualiza.
export function ContextBar({
  conn,
  health,
  auto,
  onToggleAuto,
  onOpenMenu,
}: {
  conn: Connection
  health: HealthState
  auto: boolean
  onToggleAuto: () => void
  onOpenMenu: () => void // hambúrguer só aparece < lg (abre a gaveta no celular)
}) {
  return (
    <div className="flex h-12 shrink-0 items-center gap-2 border-b border-border px-4">
      <Button
        variant="ghost"
        size="icon"
        aria-label="abrir menu"
        className="lg:hidden"
        data-testid="open-menu"
        onClick={onOpenMenu}
      >
        <Icon name="menu" />
      </Button>
      <span className={cn('h-2 w-2 rounded-full', DOT[health])} aria-hidden />
      <span className="text-sm font-medium">{conn.label}</span>
      <span className="font-mono text-[11px] text-muted">{hostOf(conn.url)}</span>
      <button
        onClick={onToggleAuto}
        data-testid="auto-refresh"
        title="recarrega a lista a cada 4s"
        aria-pressed={auto}
        className="ml-auto flex min-h-11 items-center gap-1.5 px-2 text-xs text-muted hover:text-foreground"
      >
        <span className={cn('inline-block h-2 w-2 rounded-full', auto ? 'bg-success' : 'bg-border')} />
        <span aria-live="polite">Auto-refresh {auto ? 'on' : 'off'}</span>
      </button>
    </div>
  )
}
