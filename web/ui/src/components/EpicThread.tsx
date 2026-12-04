import { useCallback, useEffect, useState } from 'react'
import { driveEpic, getIssueTree, type DriveResult } from '@/lib/api'
import type { IssueGraph, IssueGraphNode } from '@/types'
import { Card, CardTitle } from './ui/card'
import { Button } from './ui/button'

// ÉPICO-THREAD (conversa-frota, fatia 6): o épico como uma conversa CENTRALIZADA. O Driver é um
// AUTOR automático (cor âmbar) que narra o progresso (destrinchei em N · despachei #X · esperando ·
// teto de budget); cada filho é um CARD-LINK que abre a thread/refino do filho. Mesma anatomia da
// Thread de execução, um nível acima. Breadcrumb volta pro Mapa.

function childDot(state: string | null, active: boolean): string {
  if (active) return 'bg-info'
  if (state === 'closed') return 'bg-success'
  return 'bg-muted'
}

// narra o resultado do Driver em linguagem de conversa (o que ele fez nesta rodada)
function driverNarration(r: DriveResult): string[] {
  const out: string[] = []
  if (r.epic_subdividido.length)
    out.push(`🧩 destrinchei o épico em ${r.epic_subdividido.length} issues (${r.epic_subdividido.map((n) => `#${n}`).join(', ')}).`)
  if (r.dispatched.length) out.push(`▶ despachei ${r.dispatched.map((n) => `#${n}`).join(', ')}.`)
  if (r.subdivided.length) out.push(`✂️ subdividi ${r.subdivided.map((n) => `#${n}`).join(', ')}.`)
  if (r.waiting.length) out.push(`⏳ esperando ${r.waiting.map((n) => `#${n}`).join(', ')} (deps/CI).`)
  if (r.budget_blocked)
    out.push(`⛔ teto de budget estourado — gastei $${r.spent_usd.toFixed(2)} ≥ $${r.budget_usd.toFixed(2)}. Não despachei (decisão humana).`)
  if (!out.length) out.push('nada pronto p/ despachar agora.')
  return out
}

export function EpicThread({
  number,
  onBack,
  onOpenIssue,
}: {
  number: number
  onBack: () => void
  onOpenIssue: (n: number) => void
}) {
  const [graph, setGraph] = useState<IssueGraph | null>(null)
  const [drive, setDrive] = useState<DriveResult | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setGraph(await getIssueTree())
    } catch {
      /* ignore */
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])

  async function pilot() {
    setBusy(true)
    try {
      setDrive(await driveEpic(number))
      await load()
    } catch {
      /* ignore */
    } finally {
      setBusy(false)
    }
  }

  const epic = graph?.nodes.find((n) => n.number === number)
  const childNums = new Set(
    (graph?.edges ?? [])
      .filter((e) => (e.kind === 'epic-child' || e.kind === 'subissue-native') && e.from === number)
      .map((e) => e.to),
  )
  const children: IssueGraphNode[] = (graph?.nodes ?? []).filter((n) => childNums.has(n.number))
  const active = new Set(graph?.driver?.active_issues ?? [])
  const closed = children.filter((c) => c.state === 'closed').length

  return (
    <div className="flex h-[calc(100dvh-8rem)] min-h-[32rem] flex-col gap-2">
      {/* header fino + breadcrumb de volta ao Mapa */}
      <header className="flex flex-wrap items-center gap-2 border-b border-border pb-2">
        <button onClick={onBack} aria-label="voltar ao mapa" className="rounded px-1.5 py-1 text-sm text-muted hover:text-foreground">
          ← Mapa
        </button>
        <span className="font-semibold">📦 Épico #{number}</span>
        <span className="truncate text-sm text-muted">{epic?.title ?? ''}</span>
        <span className="flex-1" />
        {children.length > 0 && (
          <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-muted">
            {closed}/{children.length} filhos fechados
          </span>
        )}
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void pilot()}>
          {busy ? '▶ pilotando…' : '▶ Pilotar'}
        </Button>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <Card className="flex flex-col gap-3">
          {/* Driver como AUTOR (âmbar) — narra o que fez na última rodada */}
          {drive && (
            <div className="flex flex-col gap-0.5">
              <span className="px-1 text-[11px] font-medium text-warning">driver · automático</span>
              <div className="rounded-lg border border-border bg-background/40 p-3 text-sm">
                {driverNarration(drive).map((line, i) => (
                  <p key={i}>{line}</p>
                ))}
              </div>
            </div>
          )}
          {!drive && (
            <p className="text-sm text-muted">
              Clique <b>▶ Pilotar</b> pra o Driver avançar este épico (despacha filhas prontas,
              subdivide, respeita o teto de budget) e narrar o que fez aqui.
            </p>
          )}

          {/* filhos como card-links → abrem a thread/refino do filho */}
          <div>
            <CardTitle className="text-sm">Filhos ({children.length})</CardTitle>
            {children.length === 0 ? (
              <p className="text-sm text-muted">Nenhum filho ainda — pilote pra destrinchar o épico.</p>
            ) : (
              <ul className="flex flex-col gap-1.5" data-testid="epic-children">
                {children.map((c) => {
                  const isActive = active.has(c.number)
                  return (
                    <li key={c.number}>
                      <button
                        onClick={() => onOpenIssue(c.number)}
                        className="flex w-full items-center gap-2 rounded-lg border border-border bg-background/40 px-3 py-2 text-left text-sm hover:border-accent"
                      >
                        <span className={'inline-block size-2 rounded-full ' + childDot(c.state, isActive)} />
                        <span className="font-medium text-accent">#{c.number}</span>
                        <span className="min-w-0 flex-1 truncate">{c.title.replace(/^\[needs-human\]\s*/, '')}</span>
                        {isActive && <span className="text-[11px] text-info">● ativo</span>}
                        {c.state === 'closed' && <span className="text-[11px] text-success">✓ fechado</span>}
                        <span className="text-muted">abrir ↗</span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </Card>
      </div>
    </div>
  )
}
