import { useEffect, useMemo, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { answerInteraction, ApiError, endExecution, interruptExecution, steerExecution } from '@/lib/api'
import { collapseEvents, type DisplayItem } from '@/lib/collapse'
import { useEventStream } from '@/lib/use-event-stream'
import type { FeedEvent, Interaction, Money, Risk } from '@/types'

// PALETA variada p/ os cards de fase: cada card ganha uma cor (ciclando por índice) p/ ficarem VIVOS
// e distintos entre si — sutil (transparente), nunca gritante. O STATUS continua no avatar; aqui a
// cor é só identidade visual da fase. Valores arbitrários (hex + opacidade) → Tailwind JIT aceita.
const CARD_TINTS = [
  'border-[#6366f1]/25 bg-[#6366f1]/[0.06]', // indigo
  'border-[#a855f7]/25 bg-[#a855f7]/[0.06]', // roxo
  'border-[#ec4899]/25 bg-[#ec4899]/[0.06]', // rosa
  'border-[#f59e0b]/25 bg-[#f59e0b]/[0.06]', // laranja
  'border-[#14b8a6]/25 bg-[#14b8a6]/[0.06]', // teal
  'border-[#38bdf8]/25 bg-[#38bdf8]/[0.06]', // azul-céu
]

// rótulo humano da fase (agente do run) p/ o separador da thread contínua da issue (fatia 7)
const PHASE_LABEL: Record<string, string> = {
  refine: 'Refino',
  impl: 'Implementação',
  review: 'Review',
  correct: 'Correção',
  resolve: 'Resolução',
}
import { ApprovalCard } from './ApprovalCard'
import { Button } from './ui/button'
import { StatusAvatar } from './ui/status-avatar'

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
  footer,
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
  footer?: React.ReactNode // balão FINAL do feed, dentro da conversa (ex.: balcão de DoR/ações)
  // thread-por-issue (fatia 7): quando vem, a thread é o feed CONTÍNUO da issue (todos os runs),
  // agrupado por fase (refino→impl→…) com SUAS mensagens em cada fase — em vez do feed de 1 run.
  issueEvents?: FeedEvent[]
  phases?: Record<string, { agent: string; state: string; tokens: number; cost_usd: number }>
}) {
  const runEvents = useEventStream(id)
  const issueMode = issueEvents !== undefined
  // modo 1-run (não-issue): sempre resumido (o toggle do topo saiu no redesign full-bleed; o modo
  // issue tem toggle POR-CARD). ExecDetail sempre usa modo issue, então isto só rege o fallback.
  const items = collapseEvents(issueMode ? [] : runEvents, true)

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
    // run EM VOO ainda sem evento (ex.: impl recém-claimed rodando CI em silêncio) não teria card e
    // dava a sensação de "sumiu". Cria um grupo-placeholder (evs vazio) p/ cada run NÃO-terminal que
    // o feed ainda não cobriu, em ordem de id (a fase nova entra depois das já faladas).
    const comEvento = new Set(groups.map((g) => g.runId))
    const terminais = new Set(['done', 'failed', 'abandoned'])
    Object.keys(phases ?? {})
      .map(Number)
      .filter((rid) => !comEvento.has(rid) && !terminais.has(phases?.[String(rid)]?.state ?? ''))
      .sort((a, b) => a - b)
      .forEach((rid) => groups.push({ runId: rid, evs: [] }))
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
  const [audioNote, setAudioNote] = useState(false) // placeholder "áudio em breve"
  // auto-grow do composer: mínimo ~3 linhas (caixa maior/melhor), cresce até ~7 e depois rola.
  const autoGrow = () => {
    const el = composerRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.max(72, Math.min(el.scrollHeight, 168))}px`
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
  // ABRIR um thread (muda o id) → volta a GRUDAR no fim: o foco inicial é a ÚLTIMA mensagem (embaixo),
  // não o topo. O efeito acima então rola pro fim quando o feed carrega.
  useEffect(() => {
    setStuck(true)
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [id])
  // CONTEÚDO que cresce DEPOIS do scroll (footer do balcão de DoR que busca async, markdown, imagens)
  // deixava a view acima da última mensagem. Enquanto GRUDADO, reancora no fim quando a altura muda.
  useEffect(() => {
    const el = scrollRef.current
    const content = el?.firstElementChild
    if (!el || !content || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => {
      if (stuck) el.scrollTop = el.scrollHeight
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [stuck])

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
    } catch (e) {
      // O backend SALVA a mensagem (append kind="user") ANTES de checar a sessão — num 409 (sessão
      // não viva / run ocupado) ela JÁ foi registrada. Então limpa o campo e mostra uma NOTA (não
      // erro cru); a mensagem aparece no reload abaixo. Outros erros: mantém o texto p/ reenviar.
      if (e instanceof ApiError && e.status === 409) {
        setSteer('')
        requestAnimationFrame(autoGrow)
        setSendErr('mensagem registrada — a sessão não está ativa, o agente não vai responder agora.')
      } else {
        setSendErr('não consegui enviar — tente de novo.')
      }
    } finally {
      setSending(false)
      onChange() // RECARREGA o feed → a mensagem enviada aparece na thread (bug: não aparecia)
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
      // ferramentas usadas (🔧 N ações): removidas por ora — não agregavam na conversa (decisão do dono)
      null
    ) : it.kind === 'user' ? (
      // bolha do humano OPACA (bg-surface + borda accent): o tile não vaza sob o texto
      <div key={key} className="self-end rounded-2xl rounded-tr-sm border border-accent/60 bg-surface px-3 py-1.5 text-sm ring-1 ring-accent/20">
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

  // custo a mostrar no rodapé (chip): total da issue (modo issue) ou do run (modo 1-run)
  const footCost = issueMode
    ? issueTotal.tokens > 0 ? { tokens: issueTotal.tokens, usd: issueTotal.cost } : null
    : cost && cost.tokens > 0 ? { tokens: cost.tokens, usd: cost.cost_usd } : null

  return (
    // thread FULL-BLEED (sem card): superfície de conversa que preenche o main. Sem "Thread · issue
    // inteira" (parecer do UX) — o header de 1 linha do ExecDetail já diz o que é.
    <div data-testid="timeline" className={fill ? 'flex h-full min-h-0 flex-col' : undefined}>
      <div
        ref={scrollRef}
        role="log"
        aria-live="polite"
        aria-label={`conversa #${id}`}
        onScroll={(e) => {
          const el = e.currentTarget
          setStuck(el.scrollHeight - el.scrollTop - el.clientHeight < 80)
        }}
        className={
          // fundo unificado: a thread usa o mesmo `bg-background` de todas as telas (sem tile especial).
          // As bolhas continuam OPACAS (bg-surface) — contraste AA garantido como antes.
          'relative flex flex-col overflow-y-auto ' +
          (fill ? 'min-h-0 flex-1' : 'max-h-[60vh]')
        }
      >
        {/* coluna de LEITURA (~72ch) centralizada + ancorada embaixo (mt-auto): com pouca mensagem o
            CONTEXTO (card/fases) e as bolhas assentam JUNTOS perto do composer — sem buraco no meio.
            O header entra no FLUXO (não pinado no topo): vira a 1ª "mensagem" da conversa. */}
        <div className="mx-auto mt-auto flex w-full max-w-[72ch] flex-col gap-3 px-4 py-3">
        {header}
        {feedLen === 0 && interactions.length === 0 && (
          <div
            data-testid="thread-empty"
            className="flex flex-col items-center gap-2 py-10 text-center text-muted"
          >
            <span className="grid size-12 place-items-center rounded-2xl border border-border bg-surface text-2xl">
              ⚡
            </span>
            {/* copy num chip OPACO (não fica sobre o tile) */}
            <p className="rounded-lg bg-surface px-3 py-2 text-sm">
              Conversa iniciando… o motor vai falar aqui.
              {live && <span className="block text-[11px] text-success">sessão ao vivo</span>}
            </p>
          </div>
        )}
        {issueMode
          ? // thread CONTÍNUA da issue: cada fase (exec) é um CARD próprio, com cabeçalho estilo
            // chip (status + título) + seu toggle resumido↔detalhado. Divisor visual claro entre fases.
            phaseGroups.map((g, gi) => {
              const cardDetailed = detailedBy[g.runId] ?? false
              const cardItems = collapseEvents(g.evs, !cardDetailed)
              return (
                <div
                  key={g.runId}
                  id={`phase-${g.runId}`}
                  className={'scroll-mt-2 rounded-xl border ' + CARD_TINTS[gi % CARD_TINTS.length]}
                >
                  {/* header NÃO tem cor própria (uma cor só no card inteiro): só divisor + avatar/#run */}
                  <div className="flex flex-wrap items-center gap-2 border-b border-white/5 px-3 py-2">
                    {/* avatar do Potter tingido pelo status da FASE + #run juntos à ESQUERDA */}
                    <StatusAvatar state={g.state} label={g.state || 'fase'} className="size-5" />
                    <span className="font-mono text-[10px] text-muted">#{g.runId}</span>
                    <span className="text-sm font-semibold">{g.label}</span>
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
                    {cardItems.length > 0 ? (
                      cardItems.map((it, idx) => renderItem(it, `${g.runId}-${idx}`))
                    ) : (
                      // fase em voo que ainda não falou (ex.: impl rodando CI em silêncio)
                      <p className="text-[13px] text-muted">
                        motor iniciando… vai falar aqui.
                        {live && (
                          <span className="ml-1 inline-flex gap-1 align-middle">
                            {[0, 1, 2].map((k) => (
                              <span
                                key={k}
                                className="h-1 w-1 animate-pulse rounded-full bg-muted motion-reduce:animate-none"
                                style={{ animationDelay: `${k * 150}ms` }}
                              />
                            ))}
                          </span>
                        )}
                      </p>
                    )}
                  </div>
                </div>
              )
            })
          : items.map((it, idx) => renderItem(it, idx))}

        {/* só PENDENTES viram card (decisão ao vivo); a interação respondida já virou balões no
            feed (pergunta + resposta), salvos no session_event — some a duplicata do `✓`. */}
        {interactions
          .filter((i) => i.status === 'pending')
          .map((i) => (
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
        {/* balão FINAL (dentro da conversa): o balcão de ações/DoR assenta como a última bolha do
            feed, não como um bloco solto no topo — a conversa "termina" nas opções do que fazer. */}
        {footer && <div className="w-full max-w-[72ch] self-center">{footer}</div>}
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

      {/* LIVE BAR: ações da sessão viva (lar lógico sem a barra-título). Só quando ao vivo. */}
      {live && (
        <div
          role="status"
          className="mx-auto mt-2 flex w-full max-w-[72ch] items-center gap-2 text-[11px] text-muted"
        >
          <span className="inline-flex items-center gap-1.5 text-success">
            <span className="size-2 animate-pulse rounded-full bg-success motion-reduce:animate-none" aria-hidden />
            ao vivo
          </span>
          <span className="flex-1" />
          <Button variant="outline" size="sm" data-testid="timeline-interrupt" onClick={() => void stop()}>
            ⛔ interromper
          </Button>
          <Button variant="outline" size="sm" data-testid="timeline-end" onClick={() => void end()}>
            encerrar
          </Button>
        </div>
      )}

      {/* "em breve" (neutro, muted) — anexo/áudio têm a UI pronta; a lógica vem na #464 */}
      {audioNote && (
        <p role="status" className="mx-auto mt-2 w-full max-w-[72ch] text-[11px] text-muted">
          📎 anexos e 🎤 áudio chegam em breve.
        </p>
      )}
      {/* Composer estilo WhatsApp: barra ÚNICA arredondada — 📎 + texto + 🎤 + ➤ DENTRO. O texto
          cresce em várias linhas (auto-grow); os botões ficam no rodapé (items-end). Enter envia,
          Shift+Enter quebra linha. Anexo/áudio são placeholders visuais (lógica na #464). */}
      <div className="mx-auto mt-2 flex w-full max-w-[72ch] items-end gap-1 rounded-[22px] border border-border bg-background px-1.5 py-1 focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/50">
        <button
          type="button"
          aria-label="anexar arquivo (em breve)"
          title="anexar arquivo (em breve)"
          data-testid="timeline-attach"
          onClick={() => setAudioNote(true)}
          className="mb-0.5 shrink-0 rounded-full p-2 text-lg leading-none text-muted transition-colors hover:bg-surface hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          📎
        </button>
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
          placeholder={live ? 'orienta o agente (steer)…' : 'mensagem…'}
          className="max-h-44 min-h-[24px] flex-1 resize-none border-0 bg-transparent px-1 py-2 text-sm outline-none placeholder:text-muted focus-visible:ring-0"
        />
        <button
          type="button"
          aria-label="enviar áudio (em breve)"
          title="enviar áudio (em breve)"
          data-testid="timeline-audio"
          onClick={() => setAudioNote(true)}
          className="mb-0.5 shrink-0 rounded-full p-2 text-lg leading-none text-muted transition-colors hover:bg-surface hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          🎤
        </button>
        <button
          type="button"
          data-testid="timeline-send"
          disabled={sending || !steer.trim()}
          onClick={() => void sendSteer()}
          aria-label="enviar"
          title="enviar (Enter)"
          className="mb-0.5 shrink-0 rounded-full bg-accent p-2 text-base leading-none text-background transition-colors hover:bg-accent/90 disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          {sending ? '…' : '➤'}
        </button>
      </div>
      <div className="mx-auto mt-1 flex w-full max-w-[72ch] items-start gap-2 text-[11px] text-muted">
        <p className="flex-1">
          ⓘ fica salvo: suas mensagens, o texto do motor e o nome das ações · não é salvo: o
          raciocínio e os argumentos/resultado das ações. <span className="opacity-70">Enter envia · Shift+Enter quebra linha</span>
        </p>
        {/* custo = info de ambiente → chip discreto no rodapé (não rouba o topo) */}
        {footCost && (
          <span className="shrink-0 whitespace-nowrap font-mono tabular-nums" data-testid="timeline-cost">
            {footCost.tokens.toLocaleString()} tok{footCost.usd > 0 && ` · $${footCost.usd.toFixed(3)}`}
          </span>
        )}
      </div>
    </div>
  )
}
