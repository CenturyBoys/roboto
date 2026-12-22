import { useCallback, useEffect, useState } from 'react'
import {
  cancelExecution,
  getExecution,
  getIssue,
  getIssueEvents,
  getPrDiff,
  getTerminal,
  retryExecution,
  revertExecution,
} from '@/lib/api'
import { isPrRun } from '@/lib/fleet'
import type { ExecutionDetail, FeedEvent, IssueDetail, PrDiff, Risk, Terminal, ToolUsage } from '@/types'
import { Button } from './ui/button'
import { CardLabel } from './ui/card'
import { DorGate } from './DorGate'
import { SecretGate } from './SecretGate'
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
  // mensagem curta de ação (revert). A liberação do secret-scan virou balão na timeline (SecretGate,
  // #455); aplicar/implementar vivem no DorGate.
  const [applyMsg, setApplyMsg] = useState<string | null>(null)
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
      // run terminal PARA de pollar — EXCETO se há sessão VIVA (chat/resume num run failed/done): aí
      // continua, senão a aprovação (e eventos novos) só aparecem no inbox e NUNCA no timeline. #455
      if (!data?.live && (st === 'done' || st === 'failed' || st === 'abandoned')) return
      void load()
    }, 4000)
    return () => clearInterval(t)
  }, [load, data?.execution.state, data?.live])

  // cabeçalho da issue (título+descrição) p/ o 1º card da thread + o DoR que GATEIA o DorGate.
  // Re-busca enquanto um REFINO está em curso e quando ele CONCLUI: o refino aplica o DoR, então sem
  // re-buscar o `dor` ficava preso em "não pronto" e o botão "Implementar" só aparecia saindo e
  // voltando (#455). Degrada em silêncio se falhar.
  useEffect(() => {
    if (issueNum === null) {
      setIssue(null)
      return
    }
    void getIssue(issueNum).then(setIssue).catch(() => setIssue(null))
    const st = data?.execution.state
    const isRefine = data?.execution.agent === 'refine'
    const terminal = st === 'done' || st === 'failed' || st === 'abandoned'
    // refino ativo → poll do DoR (aparece o botão assim que fica pronto); a mudança de `state` p/
    // terminal re-dispara este efeito e faz a última busca (pega o DoR recém-aplicado).
    if (!isRefine || terminal) return
    const t = setInterval(
      () => void getIssue(issueNum).then(setIssue).catch(() => {}),
      4000,
    )
    return () => clearInterval(t)
  }, [issueNum, data?.execution.agent, data?.execution.state])

  useEffect(() => {
    void loadIssueFeed()
    const st = data?.execution.state
    const terminal = st === 'done' || st === 'failed' || st === 'abandoned'
    // poll do feed da issue enquanto há sessão VIVA **ou** o run NÃO está terminal (ex.: impl batch
    // rodando): senão o mapa de fases e o balão do run novo (#15) não aparecem sem refresh manual —
    // só o header/status atualizava. Terminal + sem sessão viva = histórico estável, não pula. #455
    if (!data?.live && terminal) return
    const t = setInterval(() => void loadIssueFeed(), 4000)
    return () => clearInterval(t)
  }, [loadIssueFeed, data?.live, data?.execution.state])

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
  if (error) return <p className="text-muted">{error}</p>
  if (!data) return <p className="text-muted">carregando…</p>
  const e = data.execution
  const isIssue = !!e.issue_id && /^\d+$/.test(e.issue_id)

  // bloco injetado no topo da thread (fatia 4/5): card da issue + capítulos. A liberação do
  // secret-scan NÃO vive aqui — virou balão no FIM da conversa (footer da timeline, #455).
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
      {applyMsg && <p className="text-xs text-accent">{applyMsg}</p>}
    </div>
  )

  // Balcão GUIADO de DoR (#455): vai como o ÚLTIMO BALÃO do feed (footer do Timeline), dentro da
  // conversa — não como bloco solto no topo. A conversa "termina" nas opções (Refinar/Aplicar/
  // Implementar, gateadas pela prontidão). `dor` já carregado no cabeçalho (evita re-fetch); a
  // autonomia o DorGate auto-busca. onDispatchRun abre o run novo aqui; onRefreshIssue recarrega.
  const dorFooter =
    e.agent === 'refine' && issueNum !== null ? (
      <DorGate
        number={issueNum}
        dor={issue?.dor}
        onDispatchRun={onOpenRun}
        onRefreshIssue={() => {
          getIssue(issueNum).then(setIssue).catch(() => {})
          void loadIssueFeed()
        }}
      />
    ) : null

  // Balão de LIBERAÇÃO do secret-scan (#455): vai como o ÚLTIMO BALÃO da conversa (footer da
  // timeline), parte do processo — não um painel no header. Liberar recarrega o feed: o evento 🔓 +
  // o run reenfileirado aparecem na hora.
  const secretFooter = data.secret_blocked ? (
    <SecretGate
      id={id}
      paths={data.secret_paths ?? []}
      onLiberated={() => {
        void load() // estado/live do run (voltou p/ a fila)
        void loadIssueFeed() // feed da issue → o evento 🔓 entra na conversa
      }}
    />
  ) : null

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
          {/* review/correct de PR: o id é um PR, não issue — rotula "PR" p/ não se passar por issue (#455) */}
          <span className="shrink-0 truncate text-sm text-muted">
            · {isPrRun(e.agent) ? 'PR' : 'issue'} {e.issue_id} · {e.agent}
          </span>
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
          footer={
            secretFooter || dorFooter ? (
              <>
                {secretFooter}
                {dorFooter}
              </>
            ) : null
          }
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
