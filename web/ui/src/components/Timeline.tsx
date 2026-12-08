import { useEffect, useMemo, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { answerInteraction, endExecution, interruptExecution, steerExecution } from '@/lib/api'
import { collapseEvents, type DisplayItem } from '@/lib/collapse'
import { useEventStream } from '@/lib/use-event-stream'
import type { FeedEvent, Interaction, Money, Risk } from '@/types'

// Fundo tileado "torre de controle" (Fatia 4): grafo técnico sutil (nós + arestas + um alvo) que se
// repete atrás da conversa — sensação de espaço infinito, como o papel do WhatsApp, mas coerente com
// o produto (NÃO corações). Alpha BAIXO baked na cor (texto sempre sobre bolha OPACA, nunca sobre o
// tile). Fica no background do PRÓPRIO elemento rolável → parado enquanto as mensagens rolam por cima.
const THREAD_TILE = (() => {
  const svg =
    "<svg xmlns='http://www.w3.org/2000/svg' width='160' height='160' viewBox='0 0 160 160'>" +
    "<g stroke='#3a4760' stroke-width='1' fill='none' stroke-opacity='0.14'>" +
    "<path d='M20 34 L70 62 L120 42 M70 62 L92 120 M120 42 L140 104'/>" +
    "<circle cx='40' cy='128' r='9'/><circle cx='40' cy='128' r='3.5'/></g>" +
    "<g fill='#3a4760' fill-opacity='0.22'>" +
    "<circle cx='20' cy='34' r='2.5'/><circle cx='70' cy='62' r='3'/><circle cx='120' cy='42' r='2.5'/>" +
    "<circle cx='92' cy='120' r='2.5'/><circle cx='140' cy='104' r='2'/></g></svg>"
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`
})()

// rótulo humano da fase (agente do run) p/ o separador da thread contínua da issue (fatia 7)
const PHASE_LABEL: Record<string, string> = {
  refine: 'Refino',
  impl: 'Implementação',
  review: 'Review',
  correct: 'Correção',
  resolve: 'Resolução',
}
// cor do dot de status da fase (card da exec na thread contínua)
function phaseDot(state: string): string {
  if (state === 'done') return 'bg-success'
  if (state === 'failed' || state === 'abandoned') return 'bg-destructive'
  if (state === 'running' || state === 'verifying') return 'bg-info'
  if (state === 'waiting') return 'bg-warning'
  return 'bg-muted'
}
import { ApprovalCard } from './ApprovalCard'
import { Button } from './ui/button'
import { Card, CardLabel } from './ui/card'
import { ToolActivity } from './ui/tool-activity'

// parseAction mora no ApprovalCard agora; re-exporto p/ compat com quem importa daqui.
export { parseAction } from './ApprovalCard'

// toggle resumido↔detalhado com CARA DE BOTÃO (borda + hover + chevron de affordance).
function SummaryToggle({ detailed, onToggle }: { detailed: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      title="alterna resumido × detalhado (toda ação + mensagem)"
      className="inline-flex items-center gap-1 rounded-md border border-border bg-background px-2 py-0.5 text-[11px] font-medium text-muted transition-colors hover:border-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent motion-reduce:transition-none"
    >
      {detailed ? '▾ detalhado' : '▸ resumido'}
    </button>
  )
}

// Autor do turno (conversa-frota, fatia 3): rótulo + cor distintos. você/worker/gerente/sistema.
// 'human'/'user' é tratado à parte (bolha à direita). Default (worker) = "agente".
const AUTHOR_LABEL: Record<string, string> = { system: 'sistema', manager: 'gerente', alert: '⚠️ atenção' }
const AUTHOR_CLASS: Record<string, string> = { system: 'text-muted', manager: 'text-warning', alert: 'text-destructive' }
const authorLabel = (a?: string) => (a && AUTHOR_LABEL[a]) || 'agente'
const authorClass = (a?: string) => (a && AUTHOR_CLASS[a]) || 'text-info'

// pílula de ações COLAPSÁVEL: clica → lista os nomes das tools do burst (args não existem no feed
// resumido; só em aprovações via parseAction). Mantém o ToolActivity como o estado fechado.
function ToolBurst({ tools }: { tools: string[] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="self-center">
      <button onClick={() => setOpen((o) => !o)} className="cursor-pointer">
        <ToolActivity tools={tools} />
      </button>
      {open && (
        <ul className="mt-1 rounded-lg border border-border bg-background/60 p-2 font-mono text-[11px] text-muted">
          {tools.map((t, i) => (
            <li key={i} className="py-0.5">
              · {t}
            </li>
          ))}
          <li className="mt-1 border-t border-border pt-1 not-italic opacity-70">
            só o nome é guardado — argumentos e resultado não são armazenados
          </li>
        </ul>
      )}
    </div>
  )
}

// "Conversar com o agente" (#274): UMA linha do tempo por execução — feed ao vivo (mensagens +
// tool-calls) + cartão de APROVAÇÃO inline (pendências do gate, #265/#267) + caixa de steer +
// interromper. Recibo por-run (tokens/$ de ExecutionDetail.cost) no rodapé — não há recibo por
// mensagem no backend; não inventamos.
export function Timeline({
  id,
  interactions,
  live,
  cost,
  risk,
  onChange,
  fill = false,
  header,
  issueEvents,
  phases,
}: {
  id: number
  interactions: Interaction[]
  live: boolean
  cost?: Money
  risk?: Risk
  onChange: () => void
  fill?: boolean // chat-first: ocupa a altura toda (feed rola internamente) em vez de max-h-60vh
  header?: React.ReactNode // conteúdo extra no topo (ex.: tira de capítulos / ações da issue)
  // thread-por-issue (fatia 7): quando vem, a thread é o feed CONTÍNUO da issue (todos os runs),
  // agrupado por fase (refino→impl→…) com SUAS mensagens em cada fase — em vez do feed de 1 run.
  issueEvents?: FeedEvent[]
  phases?: Record<string, { agent: string; state: string; tokens: number; cost_usd: number }>
}) {
  const runEvents = useEventStream(id)
  const [detailed, setDetailed] = useState(false) // resumido (default) × detalhado (toda ação/msg)
  const issueMode = issueEvents !== undefined
  const items = collapseEvents(issueMode ? [] : runEvents, !detailed)

  // modo issue: agrupa os eventos por run (execution_id) → cada grupo é uma FASE (card próprio).
  // Numera as tentativas de impl ("Implementação · tentativa N") quando há mais de uma. Guarda os
  // eventos CRUS (o colapso resumido/detalhado é por-card, decidido no render).
  const phaseGroups = useMemo(() => {
    if (!issueEvents) return []
    const groups: { runId: number; evs: FeedEvent[] }[] = []
    for (const e of issueEvents) {
      const rid = e.execution_id ?? 0
      const last = groups[groups.length - 1]
      if (last && last.runId === rid) last.evs.push(e)
      else groups.push({ runId: rid, evs: [e] })
    }
    const totalImpl = groups.filter((g) => phases?.[String(g.runId)]?.agent === 'impl').length
    let implN = 0
    return groups.map((g) => {
      const ph = phases?.[String(g.runId)]
      const agent = ph?.agent ?? ''
      let label = PHASE_LABEL[agent] ?? agent ?? 'fase'
      if (agent === 'impl' && totalImpl > 1) {
        implN += 1
        label = `Implementação · tentativa ${implN}`
      }
      return {
        runId: g.runId,
        label,
        state: ph?.state ?? '',
        tokens: ph?.tokens ?? 0,
        cost: ph?.cost_usd ?? 0,
        evs: g.evs,
      }
    })
  }, [issueEvents, phases])
  // total da issue (soma das fases) p/ mostrar no topo em modo issue
  const issueTotal = phaseGroups.reduce(
    (acc, g) => ({ tokens: acc.tokens + g.tokens, cost: acc.cost + g.cost }),
    { tokens: 0, cost: 0 },
  )
  const [steer, setSteer] = useState('')
  const [reason, setReason] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState<number | null>(null)
  const [sending, setSending] = useState(false)
  const [sendErr, setSendErr] = useState<string | null>(null) // erro de envio INLINE (não toast)
  const composerRef = useRef<HTMLTextAreaElement>(null)
  // auto-grow do composer até ~5 linhas (depois rola) — cara de app de mensagem
  const autoGrow = () => {
    const el = composerRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`
  }

  // detalhe por-CARD (cada fase/exec tem seu toggle resumido↔detalhado); default = resumido
  const [detailedBy, setDetailedBy] = useState<Record<number, boolean>>({})

  // gruda no fim enquanto o usuário não rolou pra cima; se rolou, oferece o chip "novas mensagens".
  const scrollRef = useRef<HTMLDivElement>(null)
  const [stuck, setStuck] = useState(true)
  const feedLen = issueMode
    ? phaseGroups.reduce((s, g) => s + g.evs.length, 0)
    : items.length
  useEffect(() => {
    const el = scrollRef.current
    if (el && stuck) el.scrollTop = el.scrollHeight
  }, [feedLen, interactions.length, stuck])

  async function decide(i: Interaction, answer: string) {
    if (!answer.trim()) return
    setBusy(i.id)
    try {
      await answerInteraction(i.id, answer)
      onChange()
    } finally {
      setBusy(null)
    }
  }

  async function sendSteer() {
    const text = steer.trim()
    if (!text) return
    setSending(true)
    setSendErr(null)
    try {
      await steerExecution(id, text)
      setSteer('')
      requestAnimationFrame(autoGrow) // volta à altura de 1 linha
    } catch {
      // erro PERSISTE inline (role=alert), não some como toast — o texto fica no campo p/ reenviar.
      setSendErr(
        live
          ? 'não consegui enviar — tente de novo.'
          : 'a sessão não está viva agora; não dá pra orientar o agente.',
      )
    } finally {
      setSending(false)
    }
  }

  async function stop() {
    try {
      await interruptExecution(id)
    } catch {
      /* sem sessão viva: ignora */
    }
    onChange()
  }

  async function end() {
    try {
      await endExecution(id)
    } catch {
      /* sem sessão viva: ignora */
    }
    onChange()
  }

  // um turno do feed: pílula de ações, bolha do humano (à direita), ou mensagem do agente (full-width)
  const renderItem = (it: DisplayItem, key: React.Key) =>
    it.type === 'tools' ? (
      <ToolBurst key={key} tools={it.tools} />
    ) : it.kind === 'user' ? (
      // bolha do humano OPACA (bg-surface + borda accent): o tile não vaza sob o texto
      <div key={key} className="self-end rounded-2xl rounded-tr-sm border border-accent/40 bg-surface px-3 py-1.5 text-sm">
        <span className="text-accent">você:</span> {it.text}
      </div>
    ) : (
      <div key={key} className="flex flex-col gap-0.5">
        <span className={'px-1 text-[11px] font-medium ' + authorClass(it.author)}>
          {authorLabel(it.author)}
          {it.author === 'manager' && <span className="ml-1 text-muted">· automático</span>}
        </span>
        <div
          className={
            // bolha OPACA (bg-surface): o tile do fundo nunca vaza sob o texto → contraste AA garantido
            'rounded-2xl rounded-tl-sm border p-3 text-sm shadow-sm ' +
            // alerta (ex.: escalada do auto-merge) chama atenção: cor na BORDA, fundo opaco
            (it.author === 'alert'
              ? 'border-destructive bg-surface'
              : 'border-border bg-surface')
          }
        >
          <Markdown remarkPlugins={[remarkGfm]}>{it.text}</Markdown>
        </div>
      </div>
    )

  return (
    <Card data-testid="timeline" className={fill ? 'flex h-full flex-col' : undefined}>
      <div className="flex items-center gap-2">
        <CardLabel className="!m-0 flex-1">
          Thread{' '}
          {issueMode ? (
            <span className="text-muted">· issue inteira</span>
          ) : live ? (
            <span className="text-success">· ao vivo</span>
          ) : (
            <span className="text-muted">· sessão parada</span>
          )}
        </CardLabel>
        {/* topo: total da ISSUE (soma das fases) no modo issue; custo do run no modo 1-run */}
        {issueMode
          ? issueTotal.tokens > 0 && (
              <span className="font-mono text-[11px] text-muted" data-testid="timeline-cost">
                total: {issueTotal.tokens.toLocaleString()} tok
                {issueTotal.cost > 0 && ` · $${issueTotal.cost.toFixed(3)}`}
              </span>
            )
          : cost && (
              <span className="font-mono text-[11px] text-muted" data-testid="timeline-cost">
                {cost.tokens.toLocaleString()} tok
                {cost.cost_usd > 0 && ` · $${cost.cost_usd.toFixed(3)}`}
              </span>
            )}
        {/* no modo issue o toggle é por-card (cada fase tem o seu); aqui só no feed de 1 run */}
        {!issueMode && (
          <SummaryToggle detailed={detailed} onToggle={() => setDetailed((d) => !d)} />
        )}
        {live && (
          <Button variant="outline" size="sm" data-testid="timeline-interrupt" onClick={() => void stop()}>
            ⛔ interromper
          </Button>
        )}
        {live && (
          <Button variant="outline" size="sm" data-testid="timeline-end" onClick={() => void end()}>
            encerrar
          </Button>
        )}
      </div>

      {header && <div className="mx-auto w-full max-w-[72ch]">{header}</div>}

      <div
        ref={scrollRef}
        onScroll={(e) => {
          const el = e.currentTarget
          setStuck(el.scrollHeight - el.scrollTop - el.clientHeight < 80)
        }}
        style={{ backgroundImage: THREAD_TILE, backgroundRepeat: 'repeat' }}
        className={
          'relative mt-2 flex flex-col overflow-y-auto rounded-lg ' +
          (fill ? 'min-h-0 flex-1' : 'max-h-[60vh]')
        }
      >
        {/* coluna de LEITURA (~72ch) centralizada + ancorada embaixo (mt-auto): com pouca mensagem elas
            assentam perto do composer (cara de chat), não no topo com um vazio enorme embaixo. */}
        <div className="mx-auto mt-auto flex w-full max-w-[72ch] flex-col gap-3 px-1 py-2">
        {feedLen === 0 && interactions.length === 0 && (
          <div
            data-testid="thread-empty"
            className="flex flex-col items-center gap-2 py-10 text-center text-muted"
          >
            <span className="grid size-12 place-items-center rounded-2xl border border-border bg-surface text-2xl">
              ⚡
            </span>
            <p className="text-sm">
              Conversa iniciando… o motor vai falar aqui.
              {live && <span className="block text-[11px] text-success">sessão ao vivo</span>}
            </p>
          </div>
        )}
        {issueMode
          ? // thread CONTÍNUA da issue: cada fase (exec) é um CARD próprio, com cabeçalho estilo
            // chip (status + título) + seu toggle resumido↔detalhado. Divisor visual claro entre fases.
            phaseGroups.map((g) => {
              const cardDetailed = detailedBy[g.runId] ?? false
              const cardItems = collapseEvents(g.evs, !cardDetailed)
              return (
                <div
                  key={g.runId}
                  id={`phase-${g.runId}`}
                  className="scroll-mt-2 rounded-xl border border-border bg-background"
                >
                  <div className="flex flex-wrap items-center gap-2 rounded-t-xl border-b border-border bg-surface px-3 py-2">
                    <span className={'inline-block size-2 shrink-0 rounded-full ' + phaseDot(g.state)} />
                    <span className="text-sm font-semibold">{g.label}</span>
                    <span className="font-mono text-[10px] text-muted">#{g.runId}</span>
                    <span className="flex-1" />
                    {g.tokens > 0 && (
                      <span className="font-mono text-[10px] text-muted">
                        {g.tokens.toLocaleString()} tok{g.cost > 0 && ` · $${g.cost.toFixed(4)}`}
                      </span>
                    )}
                    <SummaryToggle
                      detailed={cardDetailed}
                      onToggle={() =>
                        setDetailedBy((m) => ({ ...m, [g.runId]: !cardDetailed }))
                      }
                    />
                  </div>
                  <div className="flex flex-col gap-2 p-3">
                    {cardItems.map((it, idx) => renderItem(it, `${g.runId}-${idx}`))}
                  </div>
                </div>
              )
            })
          : items.map((it, idx) => renderItem(it, idx))}

        {interactions.map((i) => (
          <ApprovalCard
            key={i.id}
            interaction={i}
            risk={risk}
            busy={busy === i.id}
            reason={reason[i.id] ?? ''}
            onReason={(v) => setReason((r) => ({ ...r, [i.id]: v }))}
            onDecide={(ans) => void decide(i, ans)}
          />
        ))}

        {live && feedLen > 0 && (
          <div className="flex gap-1 self-start px-3 py-2" data-testid="typing">
            {[0, 1, 2].map((k) => (
              <span
                key={k}
                className="h-1.5 w-1.5 animate-pulse rounded-full bg-muted motion-reduce:animate-none"
                style={{ animationDelay: `${k * 150}ms` }}
              />
            ))}
          </div>
        )}
        </div>
      </div>

      {!stuck && (
        <button
          onClick={() => {
            setStuck(true)
            const el = scrollRef.current
            if (el) el.scrollTop = el.scrollHeight
          }}
          className="mx-auto mt-2 rounded-full border border-border bg-surface px-3 py-1 text-xs shadow-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
        >
          ↓ novas mensagens
        </button>
      )}

      {/* erro de envio INLINE e PERSISTENTE (role=alert) — não some como toast; o texto fica no campo */}
      {sendErr && (
        <div
          role="alert"
          className="mx-auto mt-2 flex w-full max-w-[72ch] items-center gap-2 rounded-lg border border-destructive/50 bg-destructive/10 px-3 py-1.5 text-xs text-destructive"
        >
          <span className="flex-1">{sendErr}</span>
          <button onClick={() => void sendSteer()} className="rounded font-medium underline hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive">
            tentar de novo
          </button>
        </div>
      )}

      <div className="mx-auto mt-2 flex w-full max-w-[72ch] items-end gap-2 border-t border-border pt-2">
        <textarea
          ref={composerRef}
          data-testid="timeline-steer"
          value={steer}
          rows={1}
          onChange={(e) => {
            setSteer(e.target.value)
            autoGrow()
          }}
          onKeyDown={(e) => {
            // Enter envia; Shift+Enter quebra linha; não envia durante composição IME; ignora repeat
            if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.repeat) return
            e.preventDefault()
            void sendSteer()
          }}
          placeholder={live ? 'orienta o agente (steer)…' : 'envie uma mensagem…'}
          className="max-h-32 flex-1 resize-none rounded-lg border border-border bg-background px-2.5 py-2 text-sm outline-none focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-accent/60"
        />
        <Button variant="default" disabled={sending} onClick={() => void sendSteer()}>
          {sending ? '…' : 'Enviar'}
        </Button>
      </div>
      <p className="mx-auto mt-1 w-full max-w-[72ch] text-[11px] text-muted">
        ⓘ fica salvo: suas mensagens, o texto do motor e o nome das ações · não é salvo: o
        raciocínio e os argumentos/resultado das ações. <span className="opacity-70">Enter envia · Shift+Enter quebra linha</span>
      </p>
    </Card>
  )
}
