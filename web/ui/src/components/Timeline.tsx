import { useEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { answerInteraction, endExecution, interruptExecution, steerExecution } from '@/lib/api'
import { collapseEvents } from '@/lib/collapse'
import { useEventStream } from '@/lib/use-event-stream'
import type { Interaction, Money, Risk } from '@/types'
import { ApprovalCard } from './ApprovalCard'
import { Button } from './ui/button'
import { Card, CardLabel } from './ui/card'
import { ToolActivity } from './ui/tool-activity'

// parseAction mora no ApprovalCard agora; re-exporto p/ compat com quem importa daqui.
export { parseAction } from './ApprovalCard'

// Autor do turno (conversa-frota, fatia 3): rótulo + cor distintos. você/worker/gerente/sistema.
// 'human'/'user' é tratado à parte (bolha à direita). Default (worker) = "agente".
const AUTHOR_LABEL: Record<string, string> = { system: 'sistema', manager: 'gerente' }
const AUTHOR_CLASS: Record<string, string> = { system: 'text-muted', manager: 'text-warning' }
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
}: {
  id: number
  interactions: Interaction[]
  live: boolean
  cost?: Money
  risk?: Risk
  onChange: () => void
  fill?: boolean // chat-first: ocupa a altura toda (feed rola internamente) em vez de max-h-60vh
  header?: React.ReactNode // conteúdo extra no topo (ex.: tira de capítulos / ações da issue)
}) {
  const events = useEventStream(id)
  const [detailed, setDetailed] = useState(false) // resumido (default) × detalhado (toda ação/msg)
  const items = collapseEvents(events, !detailed)
  const [steer, setSteer] = useState('')
  const [reason, setReason] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState<number | null>(null)
  const [sending, setSending] = useState(false)

  // gruda no fim enquanto o usuário não rolou pra cima; se rolou, oferece o chip "novas mensagens".
  const scrollRef = useRef<HTMLDivElement>(null)
  const [stuck, setStuck] = useState(true)
  useEffect(() => {
    const el = scrollRef.current
    if (el && stuck) el.scrollTop = el.scrollHeight
  }, [items.length, interactions.length, stuck])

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
    try {
      await steerExecution(id, text)
      setSteer('')
    } catch {
      /* 409 = sessão não está viva; feedback silencioso */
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

  return (
    <Card data-testid="timeline" className={fill ? 'flex h-full flex-col' : undefined}>
      <div className="flex items-center gap-2">
        <CardLabel className="!m-0 flex-1">
          Thread{' '}
          {live ? (
            <span className="text-success">· ao vivo</span>
          ) : (
            <span className="text-muted">· sessão parada</span>
          )}
        </CardLabel>
        {cost && (
          <span className="font-mono text-[11px] text-muted" data-testid="timeline-cost">
            {cost.tokens.toLocaleString()} tok{cost.cost_usd > 0 && ` · $${cost.cost_usd.toFixed(3)}`}
          </span>
        )}
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setDetailed((d) => !d)}
          title="alterna resumido × detalhado (toda ação + mensagem)"
        >
          {detailed ? 'detalhado' : 'resumido'}
        </Button>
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

      {header}

      <div
        ref={scrollRef}
        onScroll={(e) => {
          const el = e.currentTarget
          setStuck(el.scrollHeight - el.scrollTop - el.clientHeight < 40)
        }}
        className={
          'relative mt-2 flex flex-col gap-2 overflow-y-auto ' +
          (fill ? 'min-h-0 flex-1' : 'max-h-[60vh]')
        }
      >
        {items.length === 0 && interactions.length === 0 && (
          <p className="text-muted">sem eventos ainda…</p>
        )}
        {items.map((it, idx) =>
          it.type === 'tools' ? (
            <ToolBurst key={idx} tools={it.tools} />
          ) : it.kind === 'user' ? (
            <div key={idx} className="self-end rounded-lg bg-accent/15 px-3 py-1.5 text-sm">
              <span className="text-accent">você:</span> {it.text}
            </div>
          ) : (
            <div key={idx} className="flex flex-col gap-0.5">
              <span className={'px-1 text-[11px] font-medium ' + authorClass(it.author)}>
                {authorLabel(it.author)}
                {it.author === 'manager' && <span className="ml-1 text-muted">· automático</span>}
              </span>
              <div className="md rounded-lg border border-border bg-background/40 p-3 text-sm">
                <Markdown remarkPlugins={[remarkGfm]}>{it.text}</Markdown>
              </div>
            </div>
          ),
        )}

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

        {live && items.length > 0 && (
          <div className="flex gap-1 self-start px-3 py-2" data-testid="typing">
            {[0, 1, 2].map((k) => (
              <span
                key={k}
                className="h-1.5 w-1.5 animate-pulse rounded-full bg-muted"
                style={{ animationDelay: `${k * 150}ms` }}
              />
            ))}
          </div>
        )}
      </div>

      {!stuck && (
        <button
          onClick={() => {
            setStuck(true)
            const el = scrollRef.current
            if (el) el.scrollTop = el.scrollHeight
          }}
          className="mx-auto mt-2 rounded-full border border-border bg-surface px-3 py-1 text-xs shadow-xl"
        >
          ↓ novas mensagens
        </button>
      )}

      <div className="mt-2 flex items-center gap-2 border-t border-border pt-2">
        <input
          data-testid="timeline-steer"
          value={steer}
          onChange={(e) => setSteer(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void sendSteer()
          }}
          placeholder={live ? 'orienta o agente (steer)…' : 'envie uma mensagem…'}
          className="flex-1 rounded-lg border border-border bg-background px-2.5 py-2 text-sm outline-none focus:border-accent"
        />
        <Button variant="default" disabled={sending} onClick={() => void sendSteer()}>
          {sending ? '…' : 'Enviar'}
        </Button>
      </div>
      <p className="mt-1 text-[11px] text-muted">
        ⓘ fica salvo: suas mensagens, o texto do motor e o nome das ações · não é salvo: o
        raciocínio e os argumentos/resultado das ações.
      </p>
    </Card>
  )
}
