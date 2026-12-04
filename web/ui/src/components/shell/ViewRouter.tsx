import { ExecList } from '@/components/ExecList'
import { ExecDetail } from '@/components/ExecDetail'
import { Costs } from '@/components/Costs'
import { FleetMonitor } from '@/components/FleetMonitor'
import { Interactions } from '@/components/Interactions'
import { IssuesList } from '@/components/IssuesList'
import { IssueRefine } from '@/components/IssueRefine'
import { MapaPanel } from '@/components/MapaPanel'
import { EpicThread } from '@/components/EpicThread'
import { ProvidersPanel } from '@/components/ProvidersPanel'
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
  if (view === 'execs' && selected === null) return <ExecList auto={auto} onSelect={setSelected} />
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
  if (view === 'monitor') return <FleetMonitor />
  if (view === 'interactions') return <Interactions />
  if (view === 'costs') return <Costs />
  // 'models' e 'accounts' agora são a MESMA tela (Contas e modelos, agrupada por provedor)
  if (view === 'models' || view === 'accounts') return <ProvidersPanel />
  return null
}
