import { cn } from '@/lib/utils'

// Cores por estado do run (mesma semântica do viewer legado / máquina de estados do orquestrador).
// Fundo tênue por estado = a pill ANCORA a linha (regra 1). `abandoned` é NEUTRO (cinza), distinto
// de `failed` (vermelho) — não colidir dois significados na mesma cor (regra 6).
const STYLES: Record<string, string> = {
  running: 'text-info border-info/40 bg-info/10',
  verifying: 'text-info border-info/40 bg-info/10',
  waiting: 'text-warning border-warning/40 bg-warning/10',
  done: 'text-success border-success/40 bg-success/10',
  failed: 'text-destructive border-destructive/40 bg-destructive/10',
  abandoned: 'text-muted border-border bg-surface',
  queued: 'text-muted border-border',
}

// `live`: o run tem uma sessão interativa viva (co-piloto/resolução) rastreada pelo hub. A máquina
// de estados do run fica "queued" nesse caso — mas mostrar "queued" engana (a sessão está ATIVA,
// conversando). Quando live, a pill mostra um dot (success) + "ao vivo" por cima do estado cru —
// sem emoji: o 2º cue é o rótulo de texto (a11y "Color Only": cor sozinha não basta).
export function StatePill({ state, live = false }: { state: string; live?: boolean }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-bold',
        live
          ? 'text-success border-success/50 bg-success/10'
          : STYLES[state] ?? 'text-muted border-border',
      )}
    >
      {live && <span className="inline-block size-1.5 rounded-full bg-success" aria-hidden />}
      {live ? 'ao vivo' : state}
    </span>
  )
}
