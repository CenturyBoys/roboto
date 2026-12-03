import { ExecList } from '@/components/ExecList'
import { ExecDetail } from '@/components/ExecDetail'
import { Costs } from '@/components/Costs'
import { FleetMonitor } from '@/components/FleetMonitor'
import { Interactions } from '@/components/Interactions'
import { IssuesList } from '@/components/IssuesList'
import { IssueRefine } from '@/components/IssueRefine'
import { IssueTree } from '@/components/IssueTree'
import { ReviewPr } from '@/components/ReviewPr'
import { ModelsPanel } from '@/components/ModelsPanel'
import { AccountsPanel } from '@/components/AccountsPanel'
import type { View } from '@/components/shell/nav'

type Props = {
  view: View
  selected: number | null
  selectedIssue: number | null
  auto: boolean
  setSelected: (id: number | null) => void
  setSelectedIssue: (n: number | null) => void
  openRunFromIssue: (runId: number) => void
  openIssueFromMap: (n: number) => void
}

// Roteador das views — corpo idêntico ao que vivia no App.tsx (só re-alojado na casca). As views e
// seus hooks de dados NÃO mudam neste incremento (spec de UX: "lift the ViewRouter unchanged").
export function ViewRouter({
  view,
  selected,
  selectedIssue,
  auto,
  setSelected,
  setSelectedIssue,
  openRunFromIssue,
  openIssueFromMap,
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
  if (view === 'mapa')
    return <IssueTree onSelect={openIssueFromMap} onOpenExec={openRunFromIssue} />
  if (view === 'monitor') return <FleetMonitor />
  if (view === 'interactions') return <Interactions />
  if (view === 'costs') return <Costs />
  if (view === 'reviewpr') return <ReviewPr />
  if (view === 'models') return <ModelsPanel />
  if (view === 'accounts') return <AccountsPanel />
  return null
}
