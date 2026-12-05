import { useEffect, useState } from 'react'
import { listOpenPrs } from '@/lib/api'
import { IssueTree } from './IssueTree'
import { ReviewPr } from './ReviewPr'
import { Tabs, TabsList, TabsTrigger, TabsContent } from './ui/tabs'
import { Icon } from './ui/icon'

// Tela MAPA unificada: funde o mapa de issues (IssueTree) + a revisão de PRs (ReviewPr) em DUAS ABAS
// internas (primitivo Tabs/Radix). Cada painel é self-contained (traz o próprio Card e faz o próprio
// fetch) — e o TabsContent inativo DESmonta, então só o painel ativo faz fetch/poll. A aba ativa
// persiste em localStorage; o badge mostra a contagem de PRs abertos.

type Tab = 'mapa' | 'prs'

export function MapaPanel({
  onSelect,
  onOpenExec,
  onOpenEpic,
  initialTab = 'mapa',
}: {
  onSelect: (n: number) => void
  onOpenExec?: (runId: number) => void
  onOpenEpic?: (n: number) => void
  initialTab?: Tab
}) {
  const [tab, setTab] = useState<Tab>(() => {
    const saved = localStorage.getItem('mapa.tab')
    return saved === 'mapa' || saved === 'prs' ? saved : initialTab
  })
  const [prCount, setPrCount] = useState<number | null>(null)

  function pick(t: string) {
    const v = t === 'prs' ? 'prs' : 'mapa'
    setTab(v)
    localStorage.setItem('mapa.tab', v)
  }

  // contagem de PRs abertos só p/ o badge da aba (o painel ReviewPr refaz o próprio fetch ao montar)
  useEffect(() => {
    let alive = true
    listOpenPrs()
      .then((r) => {
        if (alive) setPrCount(r.prs.length)
      })
      .catch(() => {
        /* sem token/erro: badge fica oculto, a aba segue clicável */
      })
    return () => {
      alive = false
    }
  }, [])

  return (
    <Tabs value={tab} onValueChange={pick} className="space-y-3">
      <TabsList aria-label="Mapa e PRs">
        <TabsTrigger value="mapa">
          <Icon name="map" className="h-4 w-4" /> Mapa
        </TabsTrigger>
        <TabsTrigger value="prs">
          <Icon name="pr" className="h-4 w-4" /> PRs abertos
          {prCount !== null && prCount > 0 ? ` (${prCount})` : ''}
        </TabsTrigger>
      </TabsList>
      <TabsContent value="mapa">
        <IssueTree onSelect={onSelect} onOpenExec={onOpenExec} onOpenEpic={onOpenEpic} />
      </TabsContent>
      <TabsContent value="prs">
        <ReviewPr />
      </TabsContent>
    </Tabs>
  )
}
