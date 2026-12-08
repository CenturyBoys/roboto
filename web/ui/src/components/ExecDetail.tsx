import { useCallback, useEffect, useState } from 'react'
import {
  allowSecret,
  ApiError,
  applyProposal,
  cancelExecution,
  dispatchImplement,
  getExecution,
  getIssue,
  getIssueEvents,
  getPrDiff,
  getProposal,
  getTerminal,
  retryExecution,
  revertExecution,
} from '@/lib/api'
import type { ExecutionDetail, FeedEvent, IssueDetail, PrDiff, Risk, Terminal, ToolUsage } from '@/types'
import { Button } from './ui/button'
import { CardLabel } from './ui/card'
import { MarkdownView } from './MarkdownView'
import { Timeline } from './Timeline'
import { ExecChapters } from './ExecChapters'
import { StatePill } from './ui/state-pill'
import { Td, TableWrap, Th } from './ui/table'
import { Drawer, DrawerContent } from './ui/drawer'
import { Dialog, DialogContent, DialogTitle } from './ui/dialog'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from './ui/dropdown-menu'
import { ConfirmDialog } from './ui/confirm-dialog'

type Confirm = { title: string; description?: React.ReactNode; confirmLabel: string; onConfirm: () => void }

// Detalhe de uma execução — CHAT-FIRST (conversa-frota). A Thread é a tela; o header é 1 linha fina;
// os metadados secundários (repo/custo/risco/sessões do motor) vivem no drawer "Detalhes"; as ações
// raras/perigosas no menu ⋯ com confirmação; os passos da issue (aplicar/implementar) viram cards
// de ação dentro do fluxo da thread.
export function ExecDetail({
  id,
  onBack,
  onOpenRun,
}: {
  id: number
  onBack: () => void
  onOpenRun: (runId: number) => void
}) {
  const [data, setData] = useState<ExecutionDetail | null>(null)
  // thread CONTÍNUA da issue (fatia 7): o feed de TODOS os runs da issue (refino→impl→…) + suas msgs
  const [issueFeed, setIssueFeed] = useState<{
    events: FeedEvent[]
    phases: Record<string, { agent: string; state: string; tokens: number; cost_usd: number }>
  } | null>(null)
  const [issue, setIssue] = useState<IssueDetail | null>(null) // título+descrição p/ o card de topo
  const [term, setTerm] = useState<Terminal | null>(null)
  const [diff, setDiff] = useState<PrDiff | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [confirm, setConfirm] = useState<Confirm | null>(null)
  const [applyBody, setApplyBody] = useState<string | null>(null) // null = overlay fechado
  const [applyPreview, setApplyPreview] = useState(true)
  const [applyMsg, setApplyMsg] = useState<string | null>(null)
  const [applying, setApplying] = useState(false)
  const [descOpen, setDescOpen] = useState(false) // "ver mais" da descrição da issue no card de topo

  const load = useCallback(async () => {
    try {
      setData(await getExecution(id))
      setError(null)
    } catch {
      setError('erro ao carregar (token correto?)')
    }
  }, [id])

  // feed contínuo da ISSUE (todos os runs). Só quando a execução é de uma issue numérica.
  const issueNum = data?.execution.issue_id && /^\d+$/.test(data.execution.issue_id)
    ? Number(data.execution.issue_id)
    : null
  const loadIssueFeed = useCallback(async () => {
    if (issueNum === null) return
    try {
      setIssueFeed(await getIssueEvents(issueNum))
    } catch {
      /* sem feed: cai no modo de 1 run (fallback) */
    }
  }, [issueNum])

  useEffect(() => {
    void load()
    const t = setInterval(() => {
      const st = data?.execution.state
      if (st === 'done' || st === 'failed' || st === 'abandoned') return
      void load()
    }, 4000)
    return () => clearInterval(t)
  }, [load, data?.execution.state])

  // cabeçalho da issue (título+descrição) p/ o 1º card da thread — degrada em silêncio se falhar.
  useEffect(() => {
    if (issueNum === null) {
      setIssue(null)
      return
    }
    getIssue(issueNum).then(setIssue).catch(() => setIssue(null))
  }, [issueNum])

  useEffect(() => {
    void loadIssueFeed()
    const live = data?.live
    // poll do feed da issue só enquanto há sessão viva (senão é histórico estável)
    if (!live) return
    const t = setInterval(() => void loadIssueFeed(), 4000)
    return () => clearInterval(t)
  }, [loadIssueFeed, data?.live])

  async function act(fn: (id: number) => Promise<unknown>) {
    try {
      await fn(id)
      await load()
    } catch {
      /* feedback silencioso: o estado recarrega */
    }
  }

  async function showTerminal() {
    try {
      setTerm(await getTerminal(id))
    } catch {
      /* ignore */
    }
  }
  async function showDiff() {
    try {
      setDiff(await getPrDiff(id))
    } catch {
      /* ignore */
    }
  }

  async function openApply() {
    setApplyMsg(null)
    try {
      const p = await getProposal(id)
      setApplyBody(p.body || '')
    } catch {
      setApplyMsg('erro ao buscar a proposta')
    }
  }
  async function doApply() {
    if (applyBody === null || !applyBody.trim()) return
    setApplying(true)
    try {
      const r = await applyProposal(id, applyBody)
      setApplyMsg(`issue #${r.number} atualizada no GitHub ✓`)
      setApplyBody(null)
    } catch {
      setApplyMsg('erro ao aplicar na issue')
    } finally {
      setApplying(false)
    }
  }

  async function doRevert() {
    setApplyMsg(null)
    try {
      const r = await revertExecution(id)
      setApplyMsg(`revert enfileirado (execução #${r.run_id}) — revertendo o PR #${r.reverting_pr}…`)
      onOpenRun(r.run_id)
    } catch {
      setApplyMsg('não deu p/ reverter — esta execução tem um PR aberto?')
    }
  }
  async function doImplement(issueId: string) {
    setApplyMsg(null)
    try {
      const r = await dispatchImplement(Number(issueId))
      setApplyMsg(`execução #${r.run_id} criada — implementando…`)
      onOpenRun(r.run_id)
    } catch (e) {
      const detail = e instanceof ApiError && e.detail ? e.detail : ''
      setApplyMsg(detail ? `não deu p/ implementar — ${detail}` : 'não deu p/ implementar')
    }
  }
  async function doAllowSecret() {
    setApplyMsg(null)
    try {
      await allowSecret(id)
      setApplyMsg('push liberado (falso-positivo) — run reenfileirado; acompanhe o progresso.')
      await load()
    } catch {
      setApplyMsg('não deu p/ liberar — tente de novo.')
    }
  }

  if (error) return <p className="text-muted">{error}</p>
  if (!data) return <p className="text-muted">carregando…</p>
  const e = data.execution
  const isIssue = !!e.issue_id && /^\d+$/.test(e.issue_id)

  // bloco injetado no topo da thread (fatia 4/5): capítulos + alerta de secret + ações da issue
  const threadHeader = (
    <div className="flex flex-col gap-2">
      {/* 1º CARD da thread (#388): título + descrição da issue — contexto sem rolar até o começo */}
      {isIssue && issue && (
        <div
          data-testid="issue-header-card"
          className="rounded-lg border border-border bg-surface/60 p-3"
        >
          <div className="flex items-start gap-2">
            <h2 className="min-w-0 flex-1 text-sm font-semibold leading-snug">
              {issue.title || `issue #${issue.number}`}
            </h2>
            <a
              href={`https://github.com/${e.repo}/issues/${issue.number}`}
              target="_blank"
              rel="noopener"
              className="shrink-0 font-mono text-xs text-accent hover:underline"
            >
              #{issue.number} ↗
            </a>
          </div>
          {issue.body?.trim() && (
            <>
              {/* preview SEMPRE curto (3 linhas): a descrição refinada é grande e não deve inchar a
                  thread — "ver mais" abre numa TELA própria (overlay), não expande inline. */}
              <div className="markdown-body mt-1.5 line-clamp-3 text-xs text-muted">
                <MarkdownView>{issue.body}</MarkdownView>
              </div>
              <button
                onClick={() => setDescOpen(true)}
                className="mt-1 rounded text-[11px] font-medium text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                ver descrição completa ↗
              </button>
            </>
          )}
        </div>
      )}
      {isIssue && (
        <ExecChapters
          issueId={e.issue_id}
          currentId={id}
          onOpenRun={onOpenRun}
          jumpToPhase={issueFeed !== null}
        />
      )}
      {data.secret_blocked && (
        <div
          data-testid="exec-secret-alert"
          className="flex flex-wrap items-center gap-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning"
        >
          🔒 secret-scan barrou o push.
          <button
            data-testid="exec-allow-secret"
            onClick={() =>
              setConfirm({
                title: 'Liberar o push mesmo com o secret-scan positivo?',
                description:
                  'Use só se for FALSO-POSITIVO (ex.: token de exemplo). O literal será versionado e fica auditado no feed.',
                confirmLabel: 'Liberar push',
                onConfirm: () => void doAllowSecret(),
              })
            }
            className="rounded border border-warning/50 px-2 py-0.5 font-medium hover:bg-warning/10"
          >
            Liberar (falso-positivo)
          </button>
        </div>
      )}
      {/* ações da issue CONTEXTUAIS: só na fase de REFINO faz sentido aplicar a proposta / implementar
          (numa run de impl, "aplicar" gravaria a última msg — lixo — no corpo da issue). */}
      {e.agent === 'refine' && (
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => void openApply()}>
            📝 Aplicar na issue
          </Button>
          {isIssue && (
            <Button variant="outline" size="sm" onClick={() => void doImplement(e.issue_id)}>
              ▶ Implementar
            </Button>
          )}
        </div>
      )}
      {applyMsg && <p className="text-xs text-accent">{applyMsg}</p>}
    </div>
  )

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      {/* header fino de 1 linha: o essencial pra decidir num golpe (o que é, vivo?, perigoso?) */}
      <header className="flex flex-wrap items-center gap-2 border-b border-border pb-2">
        <button
          onClick={onBack}
          aria-label="voltar"
          className="rounded px-1.5 py-1 text-sm text-muted hover:text-foreground"
        >
          ← voltar
        </button>
        {/* header minimalista (parecer do UX): #id · TÍTULO da issue truncado · agente. Terminal/
            Diff/Detalhes mudaram-se pro menu ⋯. */}
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className="shrink-0 font-semibold">#{e.id}</span>
          {isIssue && issue?.title && (
            <span className="min-w-0 truncate text-sm">{issue.title}</span>
          )}
          <span className="shrink-0 truncate text-sm text-muted">· issue {e.issue_id} · {e.agent}</span>
        </div>
        <StatePill state={e.state} live={data.live} />
        <RiskPill risk={data.risk} />
        <DropdownMenu>
          <DropdownMenuTrigger
            aria-label="mais ações"
            aria-haspopup="menu"
            className="flex h-8 w-8 items-center justify-center rounded text-lg leading-none text-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            ⋯
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => void showTerminal()}>Terminal</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void showDiff()}>Diff</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setDrawerOpen(true)}>Detalhes</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void act(retryExecution)}>Retentar</DropdownMenuItem>
            <DropdownMenuItem
              destructive
              onSelect={() =>
                setConfirm({
                  title: 'Cancelar esta execução?',
                  description: 'O run é marcado como falho. Não desfaz o que já foi feito.',
                  confirmLabel: 'Cancelar run',
                  onConfirm: () => void act(cancelExecution),
                })
              }
            >
              Cancelar run
            </DropdownMenuItem>
            <DropdownMenuItem
              destructive
              onSelect={() =>
                setConfirm({
                  title: 'Reverter este PR?',
                  description: 'Abre um PR de revert e reabre a issue. O merge do revert continua humano.',
                  confirmLabel: 'Reverter PR',
                  onConfirm: () => void doRevert(),
                })
              }
            >
              <span data-testid="exec-revert">Reverter PR</span>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </header>

      {/* A THREAD OCUPA A TELA (chat-first): capítulos + ações da issue no topo, feed + composer */}
      <div className="min-h-0 flex-1">
        <Timeline
          id={id}
          interactions={data.interactions}
          live={data.live}
          cost={data.cost}
          risk={data.risk}
          onChange={() => {
            void load() // recarrega a execução (estado/live/custo)
            void loadIssueFeed() // E o feed da issue → a mensagem recém-enviada aparece na hora
          }}
          fill
          header={threadHeader}
          issueEvents={issueFeed?.events}
          phases={issueFeed?.phases}
        />
      </div>

      {/* drawer "Detalhes": metadados secundários sob 1 clique (risco expandido + sessões do motor) */}
      <Drawer open={drawerOpen} onOpenChange={setDrawerOpen}>
        <DrawerContent title={`Execução #${e.id}`}>
          <dl className="grid grid-cols-[110px_1fr] gap-y-1.5 text-sm">
            <Row k="repo" v={e.repo} />
            <Row k="issue" v={e.issue_id} />
            <Row k="agente" v={e.agent} />
            <dt className="text-muted">estado</dt>
            <dd><StatePill state={e.state} live={data.live} /></dd>
            <Row k="tentativa" v={String(e.attempt)} />
            <Row k="criado" v={e.created_at} />
            <dt className="text-muted">custo</dt>
            <dd className="font-mono text-xs text-accent">
              {data.cost.tokens.toLocaleString()} tok · ${data.cost.cost_usd.toFixed(4)}
            </dd>
            <dt className="text-muted">ferramentas</dt>
            <dd data-testid="exec-tool-usage" className="font-mono text-xs">
              <ToolUsageLine usage={data.tool_usage} />
            </dd>
            <dt className="text-muted">risco</dt>
            <dd data-testid="exec-risk" className="text-xs"><RiskBadge risk={data.risk} /></dd>
          </dl>

          <details className="mt-4 rounded-lg border border-border">
            <summary className="cursor-pointer px-3 py-2 text-sm text-muted">
              Sessões do motor ({data.sessions.length})
            </summary>
            {data.sessions.length ? (
              <TableWrap>
                <table className="w-full min-w-[320px] text-xs">
                  <thead>
                    <tr className="text-muted">
                      <Th>id</Th>
                      <Th>engine</Th>
                      <Th>sessão nativa</Th>
                      <Th>estado</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.sessions.map((s) => (
                      <tr key={s.id} className="border-t border-border">
                        <Td mono>{s.id}</Td>
                        <Td>{s.engine}</Td>
                        <Td mono>{s.native_session_id ?? '—'}</Td>
                        <Td>{s.state}</Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableWrap>
            ) : (
              <p className="px-3 py-2 text-muted">nenhuma</p>
            )}
          </details>
        </DrawerContent>
      </Drawer>

      {confirm && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirm(null)}
          title={confirm.title}
          description={confirm.description}
          confirmLabel={confirm.confirmLabel}
          onConfirm={confirm.onConfirm}
        />
      )}

      {term && (
        <div className="fixed inset-0 z-20 flex flex-col bg-background p-4" onClick={() => setTerm(null)}>
          <div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-2" onClick={(ev) => ev.stopPropagation()}>
            <CardLabel className="!m-0 flex items-center gap-2">
              Terminal da sessão
              {term.terminal_url && (
                <a className="text-accent" href={term.terminal_url} target="_blank" rel="noopener">↗ nova aba</a>
              )}
              <span className="flex-1" />
              <Button variant="ghost" size="sm" onClick={() => setTerm(null)}>fechar</Button>
            </CardLabel>
            {term.terminal_url ? (
              <iframe title="terminal da sessão" src={term.terminal_url} className="min-h-0 flex-1 w-full rounded-lg border border-border bg-black" />
            ) : (
              <p className="text-muted">{term.note ?? 'terminal off'}</p>
            )}
          </div>
        </div>
      )}

      {diff && (
        <div className="fixed inset-0 z-20 flex flex-col bg-background p-4" onClick={() => setDiff(null)}>
          <div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-2" onClick={(ev) => ev.stopPropagation()}>
            <CardLabel className="!m-0 flex items-center gap-2">
              Diff do PR
              {diff.number != null && diff.url && (
                <a className="text-accent" href={diff.url} target="_blank" rel="noopener">↗ #{diff.number}</a>
              )}
              <span className="flex-1" />
              <Button variant="ghost" size="sm" onClick={() => setDiff(null)}>fechar</Button>
            </CardLabel>
            {diff.diff ? (
              <pre className="min-h-0 flex-1 overflow-auto rounded-lg border border-border bg-background p-3 text-xs leading-relaxed">
                {diff.diff.split('\n').map((line, idx) => (
                  <div
                    key={idx}
                    className={
                      line.startsWith('+') && !line.startsWith('+++')
                        ? 'text-success'
                        : line.startsWith('-') && !line.startsWith('---')
                          ? 'text-destructive'
                          : line.startsWith('@@')
                            ? 'text-info'
                            : 'text-muted'
                    }
                  >
                    {line || ' '}
                  </div>
                ))}
              </pre>
            ) : (
              <p className="text-muted">sem PR/diff ainda para esta execução</p>
            )}
          </div>
        </div>
      )}

      {/* descrição completa da issue em TELA PRÓPRIA — Dialog Radix (Esc, foco preso/restaurado,
          aria-modal, trava scroll de fundo): o "ver mais" não incha a thread. */}
      {issue && (
        <Dialog open={descOpen} onOpenChange={setDescOpen}>
          <DialogContent className="flex max-h-[85vh] w-[min(92vw,768px)] flex-col gap-3">
            <div className="flex items-center gap-2 pr-8">
              <DialogTitle className="min-w-0 flex-1 truncate">
                {issue.title || `issue #${issue.number}`}
              </DialogTitle>
              <a
                href={`https://github.com/${e.repo}/issues/${issue.number}`}
                target="_blank"
                rel="noopener"
                className="shrink-0 font-mono text-xs text-accent hover:underline"
              >
                #{issue.number} ↗
              </a>
            </div>
            <div className="markdown-body min-h-0 flex-1 overflow-auto rounded-lg border border-border bg-background p-4 text-sm">
              <MarkdownView>{issue.body || '(sem descrição)'}</MarkdownView>
            </div>
          </DialogContent>
        </Dialog>
      )}

      {applyBody !== null && (
        <div className="fixed inset-0 z-20 flex flex-col bg-background p-4">
          <div className="mx-auto flex min-h-0 w-full max-w-3xl flex-1 flex-col gap-2">
            <div className="flex shrink-0 items-center gap-2">
              <div className="flex-1 text-sm font-bold">
                Aplicar na issue <span className="text-muted">· revise antes de salvar no GitHub</span>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setApplyPreview((p) => !p)}>
                {applyPreview ? '✏️ editar' : '👁 visualizar'}
              </Button>
              <Button variant="default" size="sm" disabled={applying} onClick={() => void doApply()}>
                {applying ? 'aplicando…' : 'confirmar e atualizar'}
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setApplyBody(null)}>cancelar</Button>
            </div>
            {applyPreview ? (
              <div className="markdown-body min-h-0 flex-1 w-full overflow-auto rounded-lg border border-border bg-surface p-3 text-sm">
                <MarkdownView>{applyBody || '(sem corpo)'}</MarkdownView>
              </div>
            ) : (
              <textarea
                value={applyBody}
                onChange={(ev) => setApplyBody(ev.target.value)}
                className="min-h-0 flex-1 w-full resize-none rounded-lg border border-border bg-surface p-3 font-mono text-xs outline-none focus:border-accent"
              />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <>
      <dt className="text-muted">{k}</dt>
      <dd className="font-mono text-xs">{v}</dd>
    </>
  )
}

// pill de risco COMPACTO p/ o header (só dot + nível). O detalhe (motivos) fica no drawer.
function RiskPill({ risk }: { risk: Risk }) {
  if (!risk) return null
  const cls =
    risk.level === 'alto' ? 'text-destructive' : risk.level === 'medio' ? 'text-warning' : 'text-success'
  const dot =
    risk.level === 'alto' ? 'bg-destructive' : risk.level === 'medio' ? 'bg-warning' : 'bg-success'
  return (
    <span
      data-testid="exec-risk-pill"
      className={`inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-[11px] font-bold ${cls}`}
      title={risk.reasons.join(' · ')}
    >
      <span className={`inline-block size-1.5 rounded-full ${dot}`} aria-hidden /> risco {risk.level}
    </span>
  )
}

// Risco determinístico (jev-guard, H) — versão EXPANDIDA (com motivos) p/ o drawer de detalhes.
function RiskBadge({ risk }: { risk: Risk }) {
  if (!risk) return <span className="text-muted">—</span>
  const color =
    risk.level === 'alto' ? 'text-destructive' : risk.level === 'medio' ? 'text-warning' : 'text-success'
  const dotColor =
    risk.level === 'alto' ? 'bg-destructive' : risk.level === 'medio' ? 'bg-warning' : 'bg-success'
  return (
    <span>
      <span className={`inline-flex items-center gap-1 font-mono font-bold ${color}`}>
        <span className={`inline-block size-2 rounded-full ${dotColor}`} aria-hidden /> {risk.level}
      </span>
      {risk.reasons.length > 0 && <span className="text-muted"> · {risk.reasons.join(' · ')}</span>}
    </span>
  )
}

// Sinal comportamental da Trilha F: % do caminho barato (code-intel) vs ler arquivo inteiro (Read).
function ToolUsageLine({ usage }: { usage: ToolUsage }) {
  if (!usage || usage.total === 0) return <span className="text-muted">sem chamadas ainda</span>
  const c = usage.by_category
  const eff = usage.efficiency
  const effColor =
    eff === null ? 'text-muted' : eff >= 0.7 ? 'text-success' : eff >= 0.4 ? 'text-warning' : 'text-destructive'
  return (
    <>
      <span className={effColor}>
        {eff === null ? 'sem navegação' : `${Math.round(eff * 100)}% semântico`}
      </span>{' '}
      <span className="text-muted">
        · code-intel {c.semantic ?? 0} · Read {c.read_full ?? 0} · busca {c.search ?? 0} · edit{' '}
        {c.edit ?? 0} · shell {c.shell ?? 0}
      </span>
    </>
  )
}
