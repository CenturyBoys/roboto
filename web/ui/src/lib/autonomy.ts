// Régua de autonomia (careful/normal/free) — 3 níveis com ícone reconhecível. Compartilhado entre o
// controle (AutonomyControl) e o card de agente (Sidebar). Merge/delete nunca são auto (D7).
export type AutonomyLevel = 'careful' | 'normal' | 'free'

export const AUTONOMY_LEVELS: AutonomyLevel[] = ['careful', 'normal', 'free']

export const AUTONOMY: Record<AutonomyLevel, { icon: string; label: string; hint: string }> = {
  careful: { icon: '🛡️', label: 'Cauteloso', hint: 'Pede seu OK antes de commit/push/PR' },
  normal: { icon: '⚖️', label: 'Normal', hint: 'Escreve livre; pede em push e abrir PR' },
  free: { icon: '🚀', label: 'Livre', hint: 'Faz tudo até abrir o PR sozinho' },
}

export const autonomyMeta = (level?: string) =>
  AUTONOMY[(level as AutonomyLevel) in AUTONOMY ? (level as AutonomyLevel) : 'free']
