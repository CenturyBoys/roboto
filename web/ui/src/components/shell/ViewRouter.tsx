import { FleetView } from '@/components/FleetView'
import { ExecDetail } from '@/components/ExecDetail'
import { Interactions } from '@/components/Interactions'
import { IssuesList } from '@/components/IssuesList'
import { IssueRefine } from '@/components/IssueRefine'
import { MapaPanel } from '@/components/MapaPanel'
import { EpicThread } from '@/components/EpicThread'
import { SettingsPanel } from '@/components/SettingsPanel'
import { Welcome } from '@/components/shell/Welcome'
import type { View } from '@/components/shell/nav'

type Props = {
  view: View
  selected: number | null
  selectedIssue: number | null
  selectedEpic: number | null
  auto: boolean
  setSelected: (id: number | null) => void
  setSelectedIssue: (n: number | null) => void
  openRunFromIssue: (runId: number) => void
  openIssueFromMap: (n: number) => void
  openEpicFromMap: (n: number) => void
  backToMapa: () => void
}

// Roteador das views — corpo idêntico ao que vivia no App.tsx (só re-alojado na casca). As views e
// seus hooks de dados NÃO mudam neste incremento (spec de UX: "lift the ViewRouter unchanged").
export function ViewRouter({
  view,
  selected,
  selectedIssue,
  selectedEpic,
  auto,
  setSelected,
  setSelectedIssue,
  openRunFromIssue,
  openIssueFromMap,
  openEpicFromMap,
  backToMapa,
}: Props) {
  // home (#389): boas-vindas limpa ao abrir — não abre a Frota sozinho; o usuário escolhe no menu.
  if (view === 'home') return <Welcome />
  // "Visão geral da frota" (clicada no menu) → o painel de busca/filtros/buckets.
  if (view === 'execs' && selected === null)
    return <FleetView auto={auto} onOpenRun={setSelected} onOpenEpic={openEpicFromMap} />
  if (view === 'execs' && selected !== null)
    return <ExecDetail id={selected} onBack={() => setSelected(null)} onOpenRun={setSelected} />
  if (view === 'issues' && selectedIssue === null) return <IssuesList onSelect={setSelectedIssue} />
  if (view === 'issues' && selectedIssue !== null)
    return (
      <IssueRefine
        number={selectedIssue}
        onBack={() => setSelectedIssue(null)}
        onOpenRun={openRunFromIssue}
      />
    )
  // 'mapa' e 'reviewpr' agora são a MESMA tela (Mapa, com abas Mapa + PRs abertos). 'reviewpr'
  // (compat / deep-link) abre direto na aba de PRs.
  if (view === 'epic' && selectedEpic !== null)
    return <EpicThread number={selectedEpic} onBack={backToMapa} onOpenIssue={openIssueFromMap} />
  if (view === 'mapa' || view === 'reviewpr' || view === 'epic')
    return (
      <MapaPanel
        onSelect={openIssueFromMap}
        onOpenExec={openRunFromIssue}
        onOpenEpic={openEpicFromMap}
        initialTab={view === 'reviewpr' ? 'prs' : 'mapa'}
      />
    )
  if (view === 'interactions') return <Interactions />
  // Configuração = abas Monitor · Comportamento do agente · Contas & Modelos (#468). As views antigas
  // (monitor/costs/accounts/models) são deep-links que abrem a Configuração na aba certa — 'costs'
  // caiu dentro do Monitor (custos é monitoramento), então aponta p/ 'monitor'.
  if (view === 'settings' || view === 'monitor' || view === 'costs' || view === 'accounts' || view === 'models')
    return (
      <SettingsPanel
        initialTab={view === 'accounts' || view === 'models' ? 'accounts' : 'monitor'}
      />
    )
  return null
}
