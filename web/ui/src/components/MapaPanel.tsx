import { useEffect, useState } from 'react'
import { listOpenPrs } from '@/lib/api'
import { IssueTree } from './IssueTree'
import { ReviewPr } from './ReviewPr'

// Tela MAPA unificada: funde o mapa de issues (IssueTree) + a revisão de PRs (ReviewPr) em DUAS ABAS
// internas. Cada painel segue self-contained (traz o próprio Card e faz o próprio fetch) — aqui só
// orquestramos a aba ativa e o badge de contagem de PRs abertos. A aba 'reviewpr' do nav some.

type Tab = 'mapa' | 'prs'

function TabBtn({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={
        'rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ' +
        (active ? 'bg-accent text-black' : 'text-muted hover:bg-surface hover:text-foreground')
      }
    >
      {children}
    </button>
  )
}

export function MapaPanel({
  onSelect,
  onOpenExec,
  initialTab = 'mapa',
}: {
  onSelect: (n: number) => void
  onOpenExec?: (runId: number) => void
  initialTab?: Tab
}) {
  const [tab, setTab] = useState<Tab>(() => {
    const saved = localStorage.getItem('mapa.tab')
    return saved === 'mapa' || saved === 'prs' ? saved : initialTab
  })
  const [prCount, setPrCount] = useState<number | null>(null)

  function pick(t: Tab) {
    setTab(t)
    localStorage.setItem('mapa.tab', t)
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
    <div className="space-y-3">
      <div role="tablist" aria-label="Mapa e PRs" className="flex gap-1">
        <TabBtn active={tab === 'mapa'} onClick={() => pick('mapa')}>
          🗺 Mapa
        </TabBtn>
        <TabBtn active={tab === 'prs'} onClick={() => pick('prs')}>
          🔀 PRs abertos{prCount !== null && prCount > 0 ? ` (${prCount})` : ''}
        </TabBtn>
      </div>
      {tab === 'mapa' ? <IssueTree onSelect={onSelect} onOpenExec={onOpenExec} /> : <ReviewPr />}
    </div>
  )
}
