import type { IconName } from '@/components/ui/icon'

// As views da torre (escopadas ao agente ativo). Ordem segue o spec de UX: Interações sobe pro 3º
// lugar (é a caixa de aprovações, alta frequência num produto centrado em confiança) e ganha badge.
export type View =
  | 'monitor'
  | 'execs'
  | 'interactions'
  | 'issues'
  | 'epic' // épico-thread (fatia 6): abre do Mapa; não é aba do nav
  | 'mapa'
  | 'costs'
  | 'reviewpr'
  | 'models'
  | 'accounts'

export type NavDef = { view: View; label: string; icon: IconName }

export const NAV: NavDef[] = [
  { view: 'monitor', label: 'Monitor', icon: 'monitor' },
  { view: 'execs', label: 'Execuções', icon: 'execs' },
  { view: 'interactions', label: 'Inbox', icon: 'bell' },
  // 'Issues' saiu do NAV: o Mapa já mostra as issues em árvore e abre o detalhe ao clicar (a view
  // 'issues' segue existindo p/ o detalhe via openIssueFromMap — só não é mais uma aba redundante).
  // 'Mapa' agora reúne o mapa de issues + a lista de PRs abertos em abas internas (a antiga aba
  // 'Revisar PR' saiu do nav; a view 'reviewpr' segue no union e abre o Mapa já na aba de PRs).
  { view: 'mapa', label: 'Mapa', icon: 'map' },
  { view: 'costs', label: 'Custos', icon: 'cost' },
  // 'Modelos' e 'Contas' fundiram numa tela só, agrupada por provedor (trilha O). A view 'models'
  // segue no union por compat, mas não é mais uma aba — tudo vive em 'accounts' (ProvidersPanel).
  { view: 'accounts', label: 'Contas e modelos', icon: 'gear' },
]

// as 4 views de alta frequência na barra inferior do celular (o resto fica na gaveta).
export const MOBILE_TABS: View[] = ['monitor', 'execs', 'interactions', 'costs']
