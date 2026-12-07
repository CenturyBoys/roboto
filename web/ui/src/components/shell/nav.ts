import type { IconName } from '@/components/ui/icon'

// As views da torre (escopadas ao agente ativo). Ordem segue o spec de UX: Interações sobe pro 3º
// lugar (é a caixa de aprovações, alta frequência num produto centrado em confiança) e ganha badge.
export type View =
  | 'home' // boas-vindas / estado-vazio da área principal (default ao abrir, #389)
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
  | 'settings' // Configuração: abas Monitor · Custos · Contas e modelos (monitor/costs/accounts entram aqui)

export type NavDef = { view: View; label: string; icon: IconName }

export const NAV: NavDef[] = [
  // 'Frota' (execs) NÃO está aqui: virou uma SEÇÃO EXPANSÍVEL própria no topo do Sidebar
  // (FleetNav — lista de conversas no rail, #388). Segue no union e no MOBILE_TABS.
  { view: 'interactions', label: 'Inbox', icon: 'bell' },
  // 'Issues' saiu do NAV: o Mapa já mostra as issues em árvore e abre o detalhe ao clicar (a view
  // 'issues' segue existindo p/ o detalhe via openIssueFromMap — só não é mais uma aba redundante).
  // 'Mapa' reúne o mapa de issues + a lista de PRs abertos em abas internas (a antiga aba 'Revisar
  // PR' saiu do nav; a view 'reviewpr' segue no union e abre o Mapa já na aba de PRs).
  { view: 'mapa', label: 'Mapa', icon: 'map' },
  // 'Configuração' reúne o que é GESTÃO (não fluxo operacional): Monitor (saúde + autonomia/flags),
  // Custos e Contas e modelos, em abas internas. monitor/costs/accounts/models seguem no union como
  // deep-link (abrem a Configuração na aba certa).
  { view: 'settings', label: 'Configuração', icon: 'gear' },
]

// as 4 views de alta frequência na barra inferior do celular (o resto fica na gaveta).
export const MOBILE_TABS: View[] = ['execs', 'interactions', 'mapa', 'settings']
