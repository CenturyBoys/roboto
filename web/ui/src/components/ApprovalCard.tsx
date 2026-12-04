import { cn } from '@/lib/utils'
import type { Interaction, Risk } from '@/types'
import { Button } from './ui/button'

// palavras que o backend trata como "aprovar" (o resto = recusar; o texto vira o motivo).
export const _APPROVE = new Set(['allow', 'aprovar', 'approve', 'sim', 'yes', 'ok'])

// o prompt de uma aprovação é o canonical_action: "<tool>\n<json dos args>". Separa p/ exibir bonito.
// Defensivo: sem newline → só a tool; args não-JSON → texto cru (não quebra).
export function parseAction(prompt: string): { tool: string; args: string } {
  const nl = prompt.indexOf('\n')
  if (nl === -1) return { tool: prompt, args: '' }
  const tool = prompt.slice(0, nl)
  const raw = prompt.slice(nl + 1)
  try {
    return { tool, args: JSON.stringify(JSON.parse(raw), null, 2) }
  } catch {
    return { tool, args: raw }
  }
}

// risco: usa o `Risk` do servidor (ExecutionDetail.risk). Sem ele (ex.: inbox), cai num fallback
// grosso por palavra no prompt — erra para o lado SEGURO (mais alto) quando em dúvida.
const _HIGH = /merge|delete|\brm\b|force|push|reset|drop|revert/i
const _MED = /write|edit|create|open|commit|apply|patch/i
function deriveLevel(prompt: string): Risk['level'] {
  if (_HIGH.test(prompt)) return 'alto'
  if (_MED.test(prompt)) return 'medio'
  return 'baixo'
}

const RISK = {
  // alto usa um vermelho MAIS claro (red-600) p/ a borda ler "perigo" num golpe — red-800 ficava
  // marrom/indistinguível do âmbar no fundo escuro.
  alto: { dot: 'bg-destructive', text: 'text-destructive', border: 'border-destructive/60', word: 'alto' },
  medio: { dot: 'bg-warning', text: 'text-warning', border: 'border-warning/40', word: 'médio' },
  baixo: { dot: 'bg-border', text: 'text-muted', border: 'border-border', word: 'baixo' },
} as const

// tool cru → verbo humano (o título tem que ser escaneável, não "Edit"). O resto fica no tool mono.
const TOOL_PT: Record<string, string> = {
  Edit: 'Editar',
  MultiEdit: 'Editar',
  NotebookEdit: 'Editar',
  Write: 'Escrever',
  Read: 'Ler',
  Bash: 'Rodar',
}

function basename(p: string): string {
  return p.split('/').filter(Boolean).pop() ?? p
}

// título humano a partir do tool + args: "Editar security.md" / "Rodar: git push…". O payload inteiro
// continua no bloco "vai executar" abaixo.
function humanTitle(tool: string, args: string): string {
  const verb = TOOL_PT[tool] ?? tool
  let obj: unknown = null
  try {
    obj = JSON.parse(args)
  } catch {
    /* args não-JSON: fica só o verbo */
  }
  if (obj && typeof obj === 'object') {
    const o = obj as Record<string, unknown>
    if (typeof o.file_path === 'string') return `${verb} ${basename(o.file_path)}`
    if (typeof o.command === 'string') return `${verb}: ${o.command.slice(0, 60)}`
  }
  return verb
}

// Cartão de decisão humana — a peça onde mora a confiança. Um só componente p/ os 3 casos (aprovação
// com call literal, decisão de opções nomeadas, pergunta aberta) + estado resolvido colapsado. É
// PRESENTACIONAL: o estado (busy/reason/answer) fica no pai; o card só chama `onDecide`. Serve tanto
// o fio da conversa (Timeline) quanto o inbox (Interactions).
export function ApprovalCard({
  interaction: i,
  risk,
  busy,
  reason,
  onReason,
  onDecide,
}: {
  interaction: Interaction
  risk?: Risk
  busy: boolean
  reason: string
  onReason: (v: string) => void
  onDecide: (answer: string) => void
}) {
  // resolvida: mantém no fio p/ auditoria, mas colapsada numa linha (o inbox nem passa resolvidas).
  if (i.status !== 'pending') {
    return (
      <div data-testid={`interaction-${i.id}`} className="self-stretch text-xs text-muted">
        ✓ {i.answer ?? 'respondido'} — {i.answered_by ?? 'você'}
      </div>
    )
  }

  const isApproval =
    i.kind === 'approval' || i.options.some((o) => _APPROVE.has(o.toLowerCase()))

  // DECISÃO de opções nomeadas (ex.: "Redis ou DB?") — não é um call; mostra o texto + opções cruas.
  if (!isApproval && i.options.length > 0) {
    return (
      <div
        data-testid={`interaction-${i.id}`}
        className="rounded-lg border border-border bg-surface p-3 text-sm"
      >
        <p className="mb-2">{i.prompt}</p>
        <div className="flex flex-wrap gap-2">
          {i.options.map((opt) => (
            <Button
              key={opt}
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => onDecide(opt)}
            >
              {opt}
            </Button>
          ))}
        </div>
      </div>
    )
  }

  // PERGUNTA aberta — campo de texto livre.
  if (!isApproval) {
    return (
      <div
        data-testid={`interaction-${i.id}`}
        className="rounded-lg border border-border bg-surface p-3 text-sm"
      >
        <p className="mb-2">{i.prompt}</p>
        <div className="flex gap-2">
          <input
            value={reason}
            onChange={(e) => onReason(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onDecide(reason)
            }}
            placeholder="sua resposta…"
            className="min-w-48 flex-1 rounded-lg border border-border bg-background px-2.5 py-1.5 text-sm outline-none focus:border-accent"
          />
          <Button size="sm" variant="default" disabled={busy} onClick={() => onDecide(reason)}>
            {busy ? '…' : 'responder'}
          </Button>
        </div>
      </div>
    )
  }

  // APROVAÇÃO — o call literal + sim/não. Borda dirigida pelo risco (alto=vermelho); o "sim" de alto
  // risco NÃO é o amarelo confortável — a recusa vira o caminho fácil.
  const level = risk?.level ?? deriveLevel(i.prompt)
  const rs = RISK[level]
  const { tool, args } = parseAction(i.prompt)
  return (
    <div
      data-testid={`approval-${i.id}`}
      className={cn('rounded-lg border bg-surface p-3 text-sm', rs.border)}
    >
      <div className="flex items-center gap-2 text-xs">
        <span className={cn('h-2 w-2 rounded-full', rs.dot)} aria-hidden />
        <span className={rs.text}>risco {rs.word}</span>
        <span className="ml-auto font-mono text-muted">
          <span>{tool}</span> · E-{i.execution_id} · aprovação
        </span>
      </div>
      <p className="mt-1.5 text-sm font-semibold">{humanTitle(tool, args)}</p>
      {risk?.reasons?.length ? (
        <p className="mt-0.5 text-[11px] text-muted">{risk.reasons.join(' · ')}</p>
      ) : null}
      {args && (
        <>
          <p className="mt-2 text-[11px] text-muted">vai executar:</p>
          {/* quebra linha (não scroll horizontal): o operador PRECISA ver o comando inteiro — clip
              horizontal é truncar o que ele está aprovando. break-all: paths/tokens longos sem espaço. */}
          <pre className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-all rounded border border-border bg-background/60 p-2 font-mono text-xs">
            {args}
          </pre>
        </>
      )}
      <p className="mt-2 text-[11px] text-muted">Esta ação pede sua confirmação.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {(i.options.length ? i.options : ['allow', 'deny']).map((opt) => {
          const approve = _APPROVE.has(opt.toLowerCase())
          const perigoSim = approve && level === 'alto'
          return (
            <Button
              key={opt}
              size="sm"
              variant={approve && !perigoSim ? 'default' : 'outline'}
              className={perigoSim ? 'border-destructive/50 text-destructive hover:border-destructive' : undefined}
              disabled={busy}
              onClick={() => onDecide(approve ? opt : reason.trim() || opt)}
            >
              {approve ? '✓ aprovar' : '✕ recusar'}
            </Button>
          )
        })}
        <input
          value={reason}
          onChange={(e) => onReason(e.target.value)}
          placeholder="motivo da recusa (opcional)…"
          className="min-w-48 flex-1 rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs outline-none focus:border-accent"
        />
      </div>
    </div>
  )
}
