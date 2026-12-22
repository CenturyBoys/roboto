import { cn } from '@/lib/utils'

// Ícones monocromáticos (stroke = currentColor) — estilo lucide/feather, sem dependência nova. Só o
// conjunto que a casca usa (nav + ações do shell). Herdam a cor do texto → respeitam a "escassez do
// amarelo" (o spec de UX): o ícone nunca puxa cor própria.
const PATHS: Record<string, React.ReactNode> = {
  monitor: <path d="M3 5h18v11H3zM8 20h8M12 16v4" />,
  execs: <path d="M4 6h16M4 12h16M4 18h10M9 6l-2 2 2 2" />,
  bell: <path d="M6 8a6 6 0 0112 0c0 7 3 7 3 9H3c0-2 3-2 3-9M10 21h4" />,
  issue: <path d="M6 3h9l4 4v14H6zM14 3v5h5" />,
  map: <path d="M5 6a2 2 0 110-4 2 2 0 010 4zM19 22a2 2 0 110-4 2 2 0 010 4zM5 6v6a4 4 0 004 4h6" />,
  cost: <path d="M12 2v20M17 6H9.5a3.5 3.5 0 000 7h5a3.5 3.5 0 010 7H6" />,
  pr: <path d="M6 4a2 2 0 110 4 2 2 0 010-4zM6 8v12M18 16a2 2 0 110 4 2 2 0 010-4zM18 16V9a3 3 0 00-3-3h-3m0-3l-3 3 3 3" />,
  models: <path d="M9 3h6v4H9zM4 10h16v4H4zM9 17h6v4H9zM12 7v3M7 14v3M17 14v3" />,
  plus: <path d="M12 5v14M5 12h14" />,
  gear: <path d="M12 9a3 3 0 100 6 3 3 0 000-6zM19 12l2 1-2 4-2-1a7 7 0 01-2 1l-.5 2h-4L8 20a7 7 0 01-2-1l-2 1-2-4 2-1a7 7 0 010-2l-2-1 2-4 2 1a7 7 0 012-1l.5-2h4l.5 2a7 7 0 012 1l2-1 2 4-2 1a7 7 0 010 2z" />,
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  close: <path d="M6 6l12 12M18 6L6 18" />,
  eye: <path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 100 6 3 3 0 000-6z" />,
  search: <path d="M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5" />,
  chevron: <path d="M9 6l6 6-6 6" />, // caret ▸ — rotaciona 90° p/ ▾ quando a seção abre
  panel: <path d="M3 4h18v16H3zM3 9h18M8 9v11" />, // "visão geral" (grid/painel)
  // aba "Comportamento do agente": knobs/sliders (config operacional)
  sliders: <path d="M4 6h8M16 6h4M4 12h4M12 12h8M4 18h12M18 18h2M12 4v4M8 10v4M16 16v4" />,
  disk: <path d="M12 3a9 9 0 100 18 9 9 0 000-18zM12 9a3 3 0 100 6 3 3 0 000-6zM12 3v6M12 15v6" />,
  cpu: <path d="M7 7h10v10H7zM9 9h6v6H9M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3" />,
  memory: <path d="M4 7h16v10H4zM7 7v10M12 7v10M17 7v10M4 20h16" />,
  docker: <path d="M4 12h3v3H4zM8 12h3v3H8zM12 12h3v3h-3M8 8h3v3H8zM12 8h3v3h-3M3 15h14a4 4 0 004-4 3 3 0 00-3 2" />,
  // Paralelismo (WIP): um bloco em fila (sequencial), blocos lado a lado (paralelo), ∞ (sem limite)
  sequential: <path d="M9 4h6v6H9zM12 10v4M9 14h6v6H9z" />,
  parallel: <path d="M3 5h6v14H3zM15 5h6v14h-6z" />,
  infinity: (
    <path d="M7 12a3 3 0 100-.01M17 12a3 3 0 100-.01M9.5 10.5l5 3M9.5 13.5l5-3" />
  ),
}

export type IconName = keyof typeof PATHS

export function Icon({ name, className }: { name: IconName; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={cn('h-4 w-4 shrink-0', className)}
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  )
}
