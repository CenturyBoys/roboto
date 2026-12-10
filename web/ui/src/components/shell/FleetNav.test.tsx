import { beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { FleetNav } from './FleetNav'
import type { Conversation } from '@/lib/fleet'

// #389: FleetNav recebe `convs` POR PROP (o hook subiu pro AppShell). Montamos duas conversas:
// 231 normal (run 70) e 232 que "precisa de você".
function conv(over: Partial<Conversation>): Conversation {
  return {
    issueId: '231', title: 'Tela de resgate', isEpic: false, latestRunId: 70,
    phaseAgent: 'impl', phaseState: 'running', attempts: 1, phaseCount: 1,
    tokens: 0, costUsd: 0, live: false, needsYou: false, updatedAt: '2026-12-01T10:05:00+00:00',
    ...over,
  }
}
const CONVS: Conversation[] = [
  conv({}),
  conv({ issueId: '232', title: 'Job de expiração', latestRunId: 71, phaseAgent: 'refine', phaseState: 'waiting', needsYou: true }),
]

beforeEach(() => {
  localStorage.setItem('frota.open', '1')
})

function setup(over: Partial<Parameters<typeof FleetNav>[0]> = {}) {
  const props = {
    execsActive: true,
    selectedRun: null as number | null,
    convs: CONVS as Conversation[] | null,
    onOpenOverview: vi.fn(),
    onOpenConversation: vi.fn(),
    onOpenEpic: vi.fn(),
    onOpenIssue: vi.fn(),
    ...over,
  }
  render(<FleetNav {...props} />)
  return props
}

test('disclosure expande/recolhe a seção (aria-expanded + hidden + persiste)', () => {
  setup()
  const btn = screen.getByTestId('frota-disclosure')
  expect(btn).toHaveAttribute('aria-expanded', 'true') // default aberto
  const section = document.getElementById('frota-section')!
  expect(section).not.toHaveAttribute('hidden')
  fireEvent.click(btn)
  expect(btn).toHaveAttribute('aria-expanded', 'false')
  // #389 HIGH 5: a seção NÃO desmonta — fica no DOM, oculta (hidden) → aria-controls válido
  expect(section).toHaveAttribute('hidden')
  expect(localStorage.getItem('frota.open')).toBe('0')
})

test('lista as conversas; clicar abre a thread (onOpenConversation com o run)', () => {
  const { onOpenConversation } = setup()
  const c = screen.getByTestId('frota-conv-231')
  expect(c).toHaveTextContent('Tela de resgate')
  expect(c).toHaveTextContent('#231')
  fireEvent.click(c)
  expect(onOpenConversation).toHaveBeenCalledWith(70)
})

test('marca a conversa ATIVA (aria-current) pelo run selecionado', () => {
  setup({ selectedRun: 70 })
  expect(screen.getByTestId('frota-conv-231')).toHaveAttribute('aria-current', 'page')
  expect(screen.getByTestId('frota-conv-232')).not.toHaveAttribute('aria-current')
})

test('"Visão geral" dispara onOpenOverview e marca ativa quando nenhum run aberto', () => {
  const { onOpenOverview } = setup({ execsActive: true, selectedRun: null })
  const ov = screen.getByTestId('frota-overview')
  expect(ov).toHaveAttribute('aria-current', 'page')
  fireEvent.click(ov)
  expect(onOpenOverview).toHaveBeenCalledOnce()
})

test('conversa que precisa de você tem indicador acessível', () => {
  setup()
  screen.getByTestId('frota-conv-232')
  expect(screen.getByRole('img', { name: 'precisa de você' })).toBeInTheDocument()
})

test('skeleton quando convs=null (1º uso, sem cache)', () => {
  setup({ convs: null })
  expect(screen.getByTestId('frota-skeleton')).toBeInTheDocument()
  expect(screen.queryByTestId('frota-conv-231')).toBeNull()
})

// Fatia 2: com épicos, a lista agrupa as filhas sob a caixa do épico (disclosure aninhado).
const GROUPED: Conversation[] = [
  conv({ issueId: '77', title: 'Pipeline de imagens', isEpic: true, latestRunId: 0, phaseAgent: '', phaseState: '', childrenTotal: 3, childrenClosed: 1 }),
  conv({ issueId: '568', title: 'Worker BullMQ', epicNumber: 77, latestRunId: 80, phaseState: 'running', live: true }),
  conv({ issueId: '900', title: 'Issue solta', latestRunId: 90 }),
]

test('Fatia 2: agrupa filhas sob o épico + "Avulsas" p/ as sem-pai', () => {
  const { onOpenEpic } = setup({ convs: GROUPED })
  // épico vira caixa clicável (abre a épico-thread)
  const epic = screen.getByTestId('frota-epic-77')
  expect(epic).toHaveTextContent('Pipeline de imagens')
  expect(epic).toHaveTextContent('1/3') // progresso fechadas/total
  fireEvent.click(epic)
  expect(onOpenEpic).toHaveBeenCalledWith(77)
  // a filha aparece aninhada (épico com filha ATIVA nasce aberto); a solta vai p/ "Avulsas"
  expect(screen.getByTestId('frota-conv-568')).toHaveTextContent('Worker BullMQ')
  expect(screen.getByText('Avulsas')).toBeInTheDocument()
})

test('Fatia 2: épico com filha ativa nasce ABERTO (filha visível)', () => {
  setup({ convs: GROUPED })
  const kids = document.getElementById('epic-77-kids')!
  expect(kids).not.toHaveAttribute('hidden') // live → aberto por default
})
