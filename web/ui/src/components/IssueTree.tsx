import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { driveEpic, getIssueTree, resolveIssue, type DriveResult } from '@/lib/api'
import { autonomyMeta } from '@/lib/autonomy'
import type { IssueGraph } from '@/types'
import { Card } from './ui/card'
import { Button } from './ui/button'
import { useToast } from './ui/toast'
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from './ui/tooltip'

// Mapa de issues (árvore/DAG): cruza as NOSSAS deps (épico→filha, depende-de) com as NATIVAS do
// GitHub (sub-issues/tracked/xref). Renderiza a HIERARQUIA indentada (épico → filha → folha) e, em
// cada nó, as arestas de DEPENDÊNCIA (bloqueios) + cross-references. Clicar num nó abre o refino.
//
// Hierarquia = arestas epic-child + subissue-native (pai → filha). Dependência = depends-on
// (filha → bloqueadora). Guard de ciclo: não revisita um nó já no caminho (DAG best-effort).
const HIERARCHY = new Set(['epic-child', 'subissue-native'])

// stale-while-revalidate do mapa (#389): "a vista inicial já existe". Ao abrir o Mapa / recarregar,
// pinta o último grafo conhecido (cache de módulo → localStorage) e revalida por baixo. Skeleton só
// no 1º uso real (nada em cache).
const _TREE_LS = 'mapa.tree.v1'
let _treeMem: IssueGraph | null = null
function loadTree(): IssueGraph | null {
  if (_treeMem !== null) return _treeMem
  try {
    const raw = localStorage.getItem(_TREE_LS)
    if (raw) _treeMem = JSON.parse(raw) as IssueGraph
  } catch {
    /* indisponível/corrompido: começa do zero */
  }
  return _treeMem
}
function persistTree(g: IssueGraph): void {
  _treeMem = g
  try {
    localStorage.setItem(_TREE_LS, JSON.stringify(g))
  } catch {
    /* quota/indisponível: o cache de módulo serve a sessão */
  }
}

function stateDot(isEpic: boolean, blocked: boolean, state: string | null): string {
  if (state === 'closed') return 'bg-border' // fechada (pode entrar como bloqueadora)
  if (blocked) return 'bg-warning' // tem bloqueio pendente
  if (isEpic) return 'bg-accent' // épico (guarda-chuva)
  return 'bg-success' // aberta e livre
}

export function IssueTree({
  onSelect,
  onOpenExec,
  onOpenEpic,
}: {
  onSelect: (n: number) => void
  onOpenExec?: (runId: number) => void
  onOpenEpic?: (n: number) => void
}) {
  const [graph, setGraph] = useState<IssueGraph | null>(() => loadTree())  // SWR: pinta o último
  const [error, setError] = useState<string | null>(null)
  const [resolving, setResolving] = useState<number | null>(null)
  const toast = useToast()

  async function doResolve(n: number) {
    setResolving(n)
    try {
      const { run_id } = await resolveIssue(n)
      toast('Sessão de resolução aberta — converse com o motor 💬', 'success')
      onOpenExec?.(run_id) // leva pro Chat da execução
    } catch {
      toast('Erro ao abrir a sessão (token?).', 'error')
    } finally {
      setResolving(null)
    }
  }
  // driver de épico: por épico, 'loading' enquanto roda, ou o resultado (prontas/despachadas/etc).
  const [drive, setDrive] = useState<Record<number, 'loading' | DriveResult>>({})

  async function doDrive(epic: number) {
    setDrive((d) => ({ ...d, [epic]: 'loading' }))
    try {
      const r = await driveEpic(epic)
      setDrive((d) => ({ ...d, [epic]: r }))
    } catch {
      setDrive((d) => {
        const { [epic]: _drop, ...rest } = d
        return rest
      })
    }
  }

  useEffect(() => {
    // auto-refresh (igual Monitor/Custos/Execuções): o mapa é vivo — issue fechada/nova aparece sem
    // F5. Antes buscava 1x ao montar → épico fechado continuava no mapa até sair e voltar.
    const load = () =>
      getIssueTree()
        .then((g) => {
          setGraph(g)
          persistTree(g) // snapshot p/ o próximo mount/reload pintar na hora (SWR)
        })
        .catch(() => setError('erro ao carregar (token correto?)'))
    void load()
    const t = setInterval(() => void load(), 8000)
    return () => clearInterval(t)
  }, [])

  // índices derivados do grafo (hierarquia, bloqueios, xref) — memoizados por grafo.
  const idx = useMemo(() => {
    const byNumber = new Map((graph?.nodes ?? []).map((n) => [n.number, n]))
    const children = new Map<number, number[]>()
    const hasParent = new Set<number>()
    const blockers = new Map<number, number[]>()
    const xref = new Map<number, number>()
    for (const e of graph?.edges ?? []) {
      if (HIERARCHY.has(e.kind)) {
        const arr = children.get(e.from) ?? []
        if (!arr.includes(e.to)) arr.push(e.to)
        children.set(e.from, arr)
        if (byNumber.has(e.to)) hasParent.add(e.to)
      } else if (e.kind === 'depends-on') {
        const arr = blockers.get(e.from) ?? []
        if (!arr.includes(e.to)) arr.push(e.to)
        blockers.set(e.from, arr)
      } else if (e.kind === 'xref') {
        xref.set(e.from, (xref.get(e.from) ?? 0) + 1)
        xref.set(e.to, (xref.get(e.to) ?? 0) + 1)
      }
    }
    return { byNumber, children, hasParent, blockers, xref }
  }, [graph])

  // estado do DRIVER por épico (pedido do dono): com o auto-advance ligado (normal/livre), o botão
  // ▶ driver do épico ACENDE quando alguma filha (toda a subárvore) tem run ativo agora; fica
  // "armado" (apagado) quando ligado mas ocioso; e neutro no cauteloso. Dado vem de graph.driver.
  const driverByEpic = useMemo(() => {
    const map = new Map<number, { state: 'active' | 'armed' | 'off'; kids: number[] }>()
    const autonomy = graph?.driver?.autonomy ?? 'free'
    const on = autonomy === 'free' || autonomy === 'normal'
    const active = new Set(graph?.driver?.active_issues ?? [])
    for (const n of graph?.nodes ?? []) {
      if (!n.is_epic) continue
      if (!on) {
        map.set(n.number, { state: 'off', kids: [] })
        continue
      }
      const kids: number[] = []
      const seen = new Set<number>()
      const walk = (p: number) => {
        for (const k of idx.children.get(p) ?? []) {
          if (seen.has(k)) continue
          seen.add(k)
          if (active.has(k)) kids.push(k)
          walk(k)
        }
      }
      walk(n.number)
      map.set(n.number, { state: kids.length ? 'active' : 'armed', kids: kids.sort((a, b) => a - b) })
    }
    return map
  }, [graph, idx])

  const autonomyMode = graph?.driver?.autonomy ?? ''

  if (error) return <p className="text-muted">{error}</p>
  if (!graph) {
    // skeleton (#389): só no 1º uso real (sem cache); com SWR o grafo já vem pintado no mount.
    return (
      <div className="flex flex-col gap-2" data-testid="mapa-skeleton" aria-hidden>
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <div
            key={i}
            className="h-7 animate-pulse rounded bg-muted/30"
            style={{ marginLeft: `${(i % 3) * 16}px`, width: `${70 - (i % 3) * 10}%` }}
          />
        ))}
      </div>
    )
  }
  if (graph.note || graph.error) {
    return <p className="text-muted">{graph.note ?? graph.error} — configure o GitHub no setup.</p>
  }
  if (!graph.nodes.length) {
    return <p className="text-muted">nenhuma issue aberta em {graph.repo} 🎉</p>
  }

  const repo = graph.repo // capturado: o closure renderNode perde o narrowing de `graph`
  // raízes = quem não é filha de ninguém; épicos primeiro, depois por número.
  const roots = graph.nodes
    .filter((n) => !idx.hasParent.has(n.number))
    .sort((a, b) => Number(b.is_epic) - Number(a.is_epic) || a.number - b.number)

  function renderNode(num: number, depth: number, path: Set<number>): ReactNode {
    const node = idx.byNumber.get(num)
    if (!node) return null
    const nextPath = new Set(path).add(num)
    const kids = (idx.children.get(num) ?? [])
      .filter((k) => idx.byNumber.has(k) && !path.has(k)) // guard de ciclo
      .sort((a, b) => a - b)
    const blockers = idx.blockers.get(num) ?? []
    const xrefs = idx.xref.get(num) ?? 0
    return (
      <div
        key={`${depth}:${num}`}
        className={depth ? 'ml-4 border-l border-border pl-3' : ''}
        data-testid={`tree-node-${num}`}
      >
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1">
          <span
            className={`inline-block h-2 w-2 shrink-0 rounded-full ${stateDot(node.is_epic, blockers.length > 0, node.state)}`}
          />
          <button
            type="button"
            onClick={() => onSelect(num)}
            className="font-mono text-sm text-accent hover:underline"
          >
            #{num}
          </button>
          {node.is_epic && (
            <span className="rounded-full bg-accent/15 px-2 py-0.5 text-[11px] text-accent">
              📦 épico
            </span>
          )}
          {node.is_epic && onOpenEpic && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                onOpenEpic(num)
              }}
              className="shrink-0 rounded-md border border-border px-2 py-0.5 text-[11px] text-muted hover:border-accent hover:text-foreground"
              title="abre a thread do épico (progresso do Driver + filhos)"
            >
              💬 thread
            </button>
          )}
          {node.is_epic && (() => {
            const dv = driverByEpic.get(num) ?? { state: 'off' as const, kids: [] as number[] }
            const loading = drive[num] === 'loading'
            // cor do botão por estado do auto-advance: ATIVO = accent aceso + ponto pulsante;
            // ARMADO = outline apagado; OFF (cauteloso) = outline neutro (padrão).
            const cls =
              dv.state === 'active'
                ? 'h-6 px-2 py-0 text-[11px] border-accent bg-accent/15 text-accent hover:bg-accent/25'
                : dv.state === 'armed'
                  ? 'h-6 px-2 py-0 text-[11px] text-muted'
                  : 'h-6 px-2 py-0 text-[11px]'
            const title =
              dv.state === 'active'
                ? `Driver automático avançando este épico — rodando agora: ${dv.kids.map((k) => `#${k}`).join(', ')}`
                : dv.state === 'armed'
                  ? 'Driver automático armado — despacha as filhas prontas deste épico sem humano'
                  : 'Driver: despacha as filhas prontas (ordem das deps), subdivide filha-épico, respeita o teto de budget'
            const label = loading
              ? '▶ rodando…'
              : dv.state === 'active'
                ? `driver · ${dv.kids.length === 1 ? `#${dv.kids[0]}` : dv.kids.length}`
                : '▶ driver'
            return (
            <Button
              variant="outline"
              className={cls}
              disabled={loading}
              onClick={() => void doDrive(num)}
              title={title}
              data-driver={dv.state}
            >
              {dv.state === 'active' && !loading && (
                <span className="relative mr-1 inline-flex h-1.5 w-1.5 align-middle">
                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-75 motion-reduce:hidden" />
                  <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-accent" />
                </span>
              )}
              {label}
            </Button>
            )
          })()}
          {/* gate de verificabilidade: issue encaminhada pro humano (device físico, decisão, QA) */}
          {node.title.startsWith('[needs-human]') && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="shrink-0 cursor-help rounded bg-warning/20 px-1.5 py-0.5 text-[11px] font-medium text-warning">
                  🧑‍💼 precisa humano
                </span>
              </TooltipTrigger>
              <TooltipContent>
                O fleet não consegue verificar isto sozinho (device físico, QA manual ou decisão de
                produto) — precisa de você
              </TooltipContent>
            </Tooltip>
          )}
          <span className="min-w-0 text-sm">
            {node.title.replace(/^\[needs-human\]\s*/, '')}
          </span>
          {node.title.startsWith('[needs-human]') && onOpenExec && (
            <button
              type="button"
              disabled={resolving === node.number}
              onClick={(e) => {
                e.stopPropagation()
                void doResolve(node.number)
              }}
              className="shrink-0 rounded-md border border-accent/60 px-2 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10 disabled:opacity-50"
              title="Abre uma sessão viva do motor pra vocês resolverem isto conversando"
            >
              {resolving === node.number ? 'abrindo…' : '💬 Resolver com o motor'}
            </button>
          )}
          {node.labels.map((l) => (
            <span
              key={l}
              className="rounded-full border border-border px-2 py-0.5 text-[11px] text-muted"
            >
              {l}
            </span>
          ))}
          {blockers.length > 0 && (
            <span className="text-[11px] text-warning" data-testid={`tree-blocked-${num}`}>
              ⛔ depende de {blockers.map((b) => `#${b}`).join(', ')}
            </span>
          )}
          {xrefs > 0 && (
            <span className="text-[11px] text-muted" title="cross-references nativas do GitHub">
              ↔ {xrefs}
            </span>
          )}
          <a
            className="text-xs text-muted hover:text-accent"
            href={`https://github.com/${repo}/issues/${num}`}
            target="_blank"
            rel="noopener"
          >
            ↗
          </a>
        </div>
        {(() => {
          const r = drive[num]
          if (!r || r === 'loading') return null
          return (
            <div className="mb-1 ml-4 rounded border border-border bg-surface/40 px-2 py-1 text-[11px] text-muted">
              {r.budget_blocked ? (
                <span className="text-warning">
                  ⛔ teto de budget estourado — gasto ${r.spent_usd.toFixed(2)} ≥ $
                  {r.budget_usd.toFixed(2)}. Não despachei (decisão humana).
                </span>
              ) : (
                <span>
                  {r.epic_subdividido?.length > 0 && (
                    <span className="text-accent">
                      🧩 destrinchei o épico em {r.epic_subdividido.length} issues (
                      {r.epic_subdividido.map((n) => `#${n}`).join(', ')}){' · '}
                    </span>
                  )}
                  {r.dispatched.length > 0 ? (
                    <span className="text-success">
                      ▶ despachei {r.dispatched.map((n) => `#${n}`).join(', ')}
                    </span>
                  ) : (
                    <span>{r.epic_subdividido?.length > 0 ? 'issues criadas' : 'nada pronto p/ despachar'}</span>
                  )}
                  {r.subdivided.length > 0 && (
                    <span className="text-accent">
                      {' · '}✂️ subdividi {r.subdivided.map((n) => `#${n}`).join(', ')}
                    </span>
                  )}
                  {r.waiting.length > 0 && <span>{' · '}⏳ esperando {r.waiting.length}</span>}
                  {r.budget_usd > 0 && (
                    <span>
                      {' · '}💲${r.spent_usd.toFixed(2)}/${r.budget_usd.toFixed(2)}
                    </span>
                  )}
                </span>
              )}
            </div>
          )
        })()}
        {kids.map((k) => renderNode(k, depth + 1, nextPath))}
      </div>
    )
  }

  return (
    <TooltipProvider delayDuration={200}>
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
        <span>
          mapa de <span className="font-mono">{graph.repo}</span> · {graph.nodes.length} issue(s)
        </span>
        {autonomyMode && (
          <span
            className="flex items-center gap-1 rounded-full bg-surface px-2 py-0.5 text-[11px]"
            title={`Autonomia: ${autonomyMeta(autonomyMode).label} — ${autonomyMeta(autonomyMode).hint}`}
          >
            {autonomyMeta(autonomyMode).icon} {autonomyMeta(autonomyMode).label}
          </span>
        )}
        <span className="flex items-center gap-1">
          <span className="inline-block h-2 w-2 rounded-full bg-accent" /> épico
        </span>
        <span className="flex items-center gap-1">
          <span className="inline-block h-2 w-2 rounded-full bg-warning" /> bloqueada
        </span>
        <span className="flex items-center gap-1">
          <span className="inline-block h-2 w-2 rounded-full bg-success" /> livre
        </span>
      </div>
      {graph.has_cycle && (
        <p className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          ⚠️ há um ciclo de dependências — o mapa é best-effort e pode repetir um ramo.
        </p>
      )}
      <Card>{roots.map((r) => renderNode(r.number, 0, new Set()))}</Card>
    </div>
    </TooltipProvider>
  )
}
