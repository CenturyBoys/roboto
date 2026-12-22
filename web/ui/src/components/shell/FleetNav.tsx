import { useMemo, useState } from 'react'
import { cn } from '@/lib/utils'
import { Icon } from '@/components/ui/icon'
import { StatusAvatar } from '@/components/ui/status-avatar'
import { isPrRun } from '@/lib/fleet'
import type { Conversation } from '@/lib/fleet'

// FROTA no RAIL (conversa-frota, #388): "Frota" vira um disclosure expansível no menu — lista de
// conversas (issue→thread), cara de app de chat. 1ª entrada = "Visão geral" (abre o painel/filtros);
// depois as conversas (atenção no topo). Clicar abre a thread na área principal.
// #389: os dados (convs) VÊM DO PAI (useConversations é chamado 1x no AppShell) → as duas instâncias
// do Sidebar (rail + gaveta) compartilham o MESMO estado; a gaveta abre já populada (não "carregando").

const PHASE_LABEL: Record<string, string> = {
  refine: 'refino', impl: 'impl', review: 'review', correct: 'correção', resolve: 'resolução',
}
const stateWord = (s: string): string =>
  ({ done: 'concluído', failed: 'falhou', abandoned: 'abandonado', running: 'rodando',
     verifying: 'verificando', waiting: 'aguarda você', queued: 'na fila' } as Record<string, string>)[s] ?? s

export function FleetNav({
  execsActive,
  selectedRun,
  convs,
  onOpenOverview,
  onOpenConversation,
  onOpenEpic,
  onOpenIssue,
}: {
  execsActive: boolean // view === 'execs' (a Frota é a view ativa)
  selectedRun: number | null // run aberto na thread (null = painel "Visão geral")
  convs: Conversation[] | null // dados do pai (#389); null = carregando (skeleton)
  onOpenOverview: () => void
  onOpenConversation: (runId: number) => void
  onOpenEpic: (n: number) => void
  onOpenIssue: (n: number) => void // filha de épico sem run → abre o refino da issue
}) {
  const [open, setOpen] = useState<boolean>(() => localStorage.getItem('frota.open') !== '0')
  const [q, setQ] = useState('')

  function toggle() {
    setOpen((o) => {
      localStorage.setItem('frota.open', o ? '0' : '1')
      return !o
    })
  }

  const overviewActive = execsActive && selectedRun === null
  const filtered = useMemo(() => {
    const list = convs ?? []
    const needle = q.trim()
    if (!needle) return list
    return list.filter((c) => c.issueId === needle || String(c.latestRunId) === needle)
  }, [convs, q])
  const needAttention = filtered.filter((c) => c.needsYou || c.live)
  const rest = filtered.filter((c) => !c.needsYou && !c.live)
  const openConv = (c: Conversation) =>
    c.latestRunId > 0
      ? onOpenConversation(c.latestRunId) // tem run → abre a thread
      : c.isEpic
        ? onOpenEpic(Number(c.issueId)) // épico sem run → épico-thread
        : onOpenIssue(Number(c.issueId)) // filha sem run → refino da issue
  const isActive = (c: Conversation) => execsActive && selectedRun === c.latestRunId
  // agrupa sob o épico (Fatia 2): cada épico vira uma caixa colapsável com as filhas indentadas; o
  // que não pertence a nenhum épico vai em "Avulsas". Buscando (q) OU sem épico nenhum → lista PLANA.
  const groups = useMemo(() => buildGroups(filtered), [filtered])
  const grouped = !q && groups.epics.length > 0

  return (
    // aberto: ocupa o espaço disponível (flex-1) p/ a lista ROLAR dentro, sem empurrar Inbox/Mapa/
    // Config pra fora (eles são shrink-0 abaixo). fechado: só o botão (shrink-0). Sem magic number vh.
    <div className={cn('flex min-h-0 flex-col', open ? 'flex-1' : 'shrink-0')}>
      {/* disclosure "Frota" */}
      <button
        onClick={toggle}
        aria-expanded={open}
        aria-controls="frota-section"
        data-testid="frota-disclosure"
        className="flex w-full shrink-0 items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-muted transition-colors hover:bg-background/50 hover:text-foreground"
      >
        <Icon name="execs" />
        <span className="flex-1 text-left font-medium">Frota</span>
        <Icon
          name="chevron"
          className={cn('h-4 w-4 transition-transform', open ? 'rotate-90' : '')}
        />
      </button>

      {/* sempre no DOM (hidden quando fechado) — o aria-controls aponta p/ um id existente (#389) */}
      <div
        id="frota-section"
        role="region"
        aria-label="Conversas da frota"
        hidden={!open}
        className="ml-4 flex min-h-0 flex-1 flex-col border-l border-border pl-2"
      >
        {/* 1ª entrada: Visão geral (abre o painel/filtros) — distinta das conversas */}
        <div className="relative shrink-0">
          {overviewActive && (
            <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />
          )}
          <button
            onClick={onOpenOverview}
            aria-current={overviewActive ? 'page' : undefined}
            data-testid="frota-overview"
            className={cn(
              'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm transition-colors',
              overviewActive ? 'bg-background font-medium text-foreground' : 'text-muted hover:bg-background/50 hover:text-foreground',
            )}
          >
            <Icon name="panel" className="h-4 w-4 shrink-0" />
            <span className="flex-1">Visão geral da frota</span>
          </button>
        </div>

        {/* busca fina (os filtros ricos por fase/bucket moram no painel "Visão geral") */}
        <div className="relative my-1 shrink-0">
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value.replace(/[^0-9]/g, ''))}
            inputMode="numeric"
            placeholder="buscar por #…"
            aria-label="buscar conversa por número da issue ou da execução"
            className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
          />
        </div>

        {/* lista rolável — flex-1 + min-h-0 + overflow: rola DENTRO, não empurra os itens-raiz */}
        <div className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto pr-0.5">
          {convs === null ? (
            <ConvSkeleton />
          ) : filtered.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted">{q ? `nada p/ "${q}"` : 'nenhuma conversa'}</p>
          ) : grouped ? (
            <>
              {groups.epics.map((e) => (
                <EpicGroup
                  key={e.issueId}
                  epic={e}
                  kids={groups.kidsByEpic.get(e.issueId) ?? []}
                  isActive={isActive}
                  openConv={openConv}
                  onOpenEpic={onOpenEpic}
                />
              ))}
              {groups.avulsas.length > 0 && (
                <AvulsasGroup convs={groups.avulsas} isActive={isActive} openConv={openConv} />
              )}
            </>
          ) : (
            <>
              {needAttention.map((c) => (
                <ConvItem key={c.issueId} c={c} active={isActive(c)} onOpen={() => openConv(c)} />
              ))}
              {rest.map((c) => (
                <ConvItem key={c.issueId} c={c} active={isActive(c)} onOpen={() => openConv(c)} />
              ))}
            </>
          )}
        </div>
      </div>
    </div>
  )
}

// skeleton (#389): placeholder animado enquanto os dados não chegam — em vez de "carregando…"/vazio.
function ConvSkeleton() {
  return (
    <div className="flex flex-col gap-1 p-1" data-testid="frota-skeleton" aria-hidden>
      {[0, 1, 2, 3, 4].map((i) => (
        <div key={i} className="flex items-start gap-2 px-1 py-1.5">
          <span className="mt-1 size-2 shrink-0 animate-pulse rounded-full bg-muted/50" />
          <span className="min-w-0 flex-1">
            <span className="block h-3 w-[70%] animate-pulse rounded bg-muted/40" />
            <span className="mt-1 block h-2 w-[40%] animate-pulse rounded bg-muted/30" />
          </span>
        </div>
      ))}
    </div>
  )
}

// agrupa as conversas sob o épico-pai (Fatia 2). Filha com `epicNumber` cujo épico está na lista vai
// pro grupo dele; o resto é "Avulsas". Épicos ordenados por ATENÇÃO (needsYou/live, próprio ou de
// alguma filha) e depois por última atividade — o que pede você sobe.
type Groups = { epics: Conversation[]; kidsByEpic: Map<string, Conversation[]>; avulsas: Conversation[] }
function buildGroups(convs: Conversation[]): Groups {
  const epics = convs.filter((c) => c.isEpic)
  const epicIds = new Set(epics.map((e) => e.issueId))
  const kidsByEpic = new Map<string, Conversation[]>()
  const avulsas: Conversation[] = []
  for (const c of convs) {
    if (c.isEpic) continue
    const ep = c.epicNumber != null ? String(c.epicNumber) : null
    if (ep && epicIds.has(ep)) kidsByEpic.set(ep, [...(kidsByEpic.get(ep) ?? []), c])
    else avulsas.push(c)
  }
  const attn = (e: Conversation) =>
    e.needsYou || e.live || (kidsByEpic.get(e.issueId) ?? []).some((k) => k.needsYou || k.live) ? 0 : 1
  epics.sort((a, b) => attn(a) - attn(b) || b.updatedAt.localeCompare(a.updatedAt))
  return { epics, kidsByEpic, avulsas }
}

const ACTIVE_PHASES = new Set(['running', 'verifying', 'waiting', 'queued'])

function EpicGroup({
  epic, kids, isActive, openConv, onOpenEpic,
}: {
  epic: Conversation
  kids: Conversation[]
  isActive: (c: Conversation) => boolean
  openConv: (c: Conversation) => void
  onOpenEpic: (n: number) => void
}) {
  const storeKey = `frota.epic.${epic.issueId}`
  // default: épico COM trabalho ativo nasce ABERTO; os demais colapsados (não deixa o rail quilométrico).
  const hasActive =
    epic.live || epic.needsYou || kids.some((k) => k.live || k.needsYou || ACTIVE_PHASES.has(k.phaseState))
  const [open, setOpen] = useState<boolean>(() => {
    const v = localStorage.getItem(storeKey)
    return v === null ? hasActive : v === '1'
  })
  const toggle = () =>
    setOpen((o) => {
      localStorage.setItem(storeKey, o ? '0' : '1')
      return !o
    })
  const total = epic.childrenTotal ?? kids.length
  const closed = epic.childrenClosed ?? 0
  const liveBadge = epic.live || kids.some((k) => k.live)
  const needBadge = epic.needsYou || kids.some((k) => k.needsYou)
  const kidsId = `epic-${epic.issueId}-kids`
  return (
    <div className="mt-1 first:mt-0">
      <div className="flex items-center gap-0.5">
        <button
          onClick={toggle}
          aria-expanded={open}
          aria-controls={kidsId}
          aria-label={`${open ? 'recolher' : 'expandir'} épico ${epic.title}`}
          className="shrink-0 rounded p-1 text-muted hover:bg-background/50 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
        >
          <Icon name="chevron" className={cn('h-3.5 w-3.5 transition-transform', open ? 'rotate-90' : '')} />
        </button>
        <button
          onClick={() => onOpenEpic(Number(epic.issueId))}
          data-testid={`frota-epic-${epic.issueId}`}
          className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-1.5 py-1.5 text-left transition-colors hover:bg-background/50"
        >
          <Icon name="execs" className="h-4 w-4 shrink-0 text-accent" aria-hidden />
          <span className="min-w-0 flex-1 truncate text-[13px] font-semibold leading-tight">{epic.title}</span>
          {needBadge ? (
            <span className="size-2 shrink-0 rounded-full bg-destructive" role="img" aria-label="precisa de você" title="precisa de você" />
          ) : liveBadge ? (
            <span className="size-2 shrink-0 animate-pulse rounded-full bg-success" role="img" aria-label="ao vivo" title="ao vivo" />
          ) : null}
          <span className="shrink-0 text-[11px] tabular-nums text-muted" title={`${closed} de ${total} filhas fechadas`}>
            {closed}/{total}
          </span>
        </button>
      </div>
      <ul
        id={kidsId}
        role="group"
        aria-label={`filhas do épico ${epic.title}`}
        hidden={!open}
        className="ml-3 mt-0.5 flex flex-col gap-0.5 border-l border-border pl-2"
      >
        {kids.length === 0 ? (
          <li className="px-2 py-1 text-[11px] text-muted">sem filhas abertas</li>
        ) : (
          kids.map((k) => <ConvItem key={k.issueId} c={k} active={isActive(k)} onOpen={() => openConv(k)} />)
        )}
      </ul>
    </div>
  )
}

function AvulsasGroup({
  convs, isActive, openConv,
}: {
  convs: Conversation[]
  isActive: (c: Conversation) => boolean
  openConv: (c: Conversation) => void
}) {
  const [open, setOpen] = useState<boolean>(() => localStorage.getItem('frota.avulsas') === '1')
  const toggle = () =>
    setOpen((o) => {
      localStorage.setItem('frota.avulsas', o ? '0' : '1')
      return !o
    })
  return (
    <div className="mt-1">
      <button
        onClick={toggle}
        aria-expanded={open}
        aria-controls="frota-avulsas-kids"
        className="flex w-full items-center gap-1 rounded-lg px-1.5 py-1.5 text-left text-[11px] uppercase tracking-wide text-muted transition-colors hover:bg-background/50 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <Icon name="chevron" className={cn('h-3.5 w-3.5 transition-transform', open ? 'rotate-90' : '')} />
        <span className="flex-1">Avulsas</span>
        <span className="tabular-nums">{convs.length}</span>
      </button>
      <ul id="frota-avulsas-kids" role="group" aria-label="conversas sem épico" hidden={!open} className="flex flex-col gap-0.5">
        {convs.map((c) => (
          <ConvItem key={c.issueId} c={c} active={isActive(c)} onOpen={() => openConv(c)} />
        ))}
      </ul>
    </div>
  )
}

function ConvItem({ c, active, onOpen }: { c: Conversation; active: boolean; onOpen: () => void }) {
  const phase = PHASE_LABEL[c.phaseAgent] ?? c.phaseAgent
  return (
    <div className="relative">
      {active && <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded bg-accent" aria-hidden />}
      <button
        onClick={onOpen}
        aria-current={active ? 'page' : undefined}
        data-testid={`frota-conv-${c.issueId}`}
        className={cn(
          'flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition-colors active:scale-[0.99]',
          // contraste do ativo reforçado (#389): fundo accent/20 + texto medium (não só a barra)
          active ? 'bg-accent/20 font-medium text-foreground' : 'hover:bg-background/50',
        )}
      >
        {/* AVATAR pixel-art do Potter TINGIDO pelo status (ex-pontinho) — cara de app de mensagem; a
            fase por extenso vive na linha 2, então o status nunca é só por cor */}
        <StatusAvatar
          state={c.phaseState}
          live={c.live}
          epic={c.isEpic}
          label={c.isEpic ? 'épico' : stateWord(c.phaseState)}
          className="mt-[1px] size-6"
        />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] leading-tight">{c.title || `issue #${c.issueId}`}</span>
          <span className="block truncate text-[11px] leading-tight text-muted">
            {/* review/correct: o nº é de um PR, não de uma issue — rotula "PR #" (#455) */}
            {isPrRun(c.phaseAgent) ? 'PR ' : ''}#{c.issueId} ·{' '}
            {c.isEpic
              ? 'épico'
              : c.latestRunId === 0
                ? 'sem atividade ainda'
                : `${phase} · ${stateWord(c.phaseState)}`}
          </span>
        </span>
        {/* indicador compacto de atenção: texto no aria-label (não só cor) */}
        {c.needsYou ? (
          <span
            className="mt-1 size-2 shrink-0 rounded-full bg-destructive"
            role="img"
            aria-label="precisa de você"
            title="precisa de você"
          />
        ) : c.live ? (
          <span
            className="mt-1 size-2 shrink-0 animate-pulse rounded-full bg-success"
            role="img"
            aria-label="sessão ao vivo"
            title="ao vivo"
          />
        ) : null}
      </button>
    </div>
  )
}
