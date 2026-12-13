// Status canônico do fleet (RF3): o vocabulário ÚNICO de status para onde o de→para de cada SaaS
// aponta. Os valores são os slugs REAIS do backend (StrEnum HIFENIZADO — ex.: 'in-progress', nunca
// 'in_progress'); o `STATUS_LABEL` dá o rótulo pt-BR p/ a UI. Compartilhado pelo editor e por quem
// mais precisar renderizar um status canônico.
export const STATUS_CANONICO = [
  'backlog',
  'to-do',
  'in-progress',
  'in-review',
  'blocked',
  'waiting',
  'done',
  'failed',
] as const

export type StatusCanonico = (typeof STATUS_CANONICO)[number]

export const STATUS_LABEL: Record<StatusCanonico, string> = {
  backlog: 'Backlog',
  'to-do': 'A fazer',
  'in-progress': 'Em andamento',
  'in-review': 'Em revisão',
  blocked: 'Bloqueado',
  waiting: 'Aguardando',
  done: 'Concluído',
  failed: 'Falhou',
}
