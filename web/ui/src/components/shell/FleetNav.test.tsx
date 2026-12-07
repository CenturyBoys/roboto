import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { FleetNav } from './FleetNav'

// duas conversas: uma que "precisa de você" (atenção) e uma normal; o hook busca /executions +
// /issues/tree + /costs + /interactions. Montamos o mínimo p/ groupConversations render 2 linhas.
const EXECS = {
  executions: [
    { id: 70, issue_id: '231', agent: 'impl', state: 'running', attempt: 1, repo: 'o/r', created_at: '2026-12-01T10:00:00+00:00', updated_at: '2026-12-01T10:05:00+00:00' },
    { id: 71, issue_id: '232', agent: 'refine', state: 'waiting', attempt: 1, repo: 'o/r', created_at: '2026-12-01T09:00:00+00:00', updated_at: '2026-12-01T09:30:00+00:00' },
  ],
}
const TREE = { nodes: [{ number: 231, title: 'Tela de resgate' }, { number: 232, title: 'Job de expiração' }], edges: [] }
const INTER = { interactions: [{ id: 5, execution_id: 71, status: 'pending' }] } // 232 precisa de você

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  localStorage.setItem('frota.open', '1')
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = String(url)
      const body = u.includes('/executions')
        ? EXECS
        : u.endsWith('/issues/tree')
          ? TREE
          : u.endsWith('/interactions')
            ? INTER
            : u.endsWith('/costs')
              ? { by_execution: [] }
              : {}
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }),
  )
})
afterEach(() => vi.unstubAllGlobals())

function setup(over: Partial<Parameters<typeof FleetNav>[0]> = {}) {
  const props = {
    execsActive: true,
    selectedRun: null as number | null,
    auto: false,
    onOpenOverview: vi.fn(),
    onOpenConversation: vi.fn(),
    onOpenEpic: vi.fn(),
    ...over,
  }
  render(<FleetNav {...props} />)
  return props
}

test('disclosure expande/recolhe a seção (aria-expanded + persiste)', async () => {
  setup()
  const btn = screen.getByTestId('frota-disclosure')
  expect(btn).toHaveAttribute('aria-expanded', 'true') // default aberto
  expect(screen.getByTestId('frota-overview')).toBeInTheDocument()
  fireEvent.click(btn)
  expect(btn).toHaveAttribute('aria-expanded', 'false')
  expect(screen.queryByTestId('frota-overview')).toBeNull() // recolheu
  expect(localStorage.getItem('frota.open')).toBe('0')
})

test('lista as conversas; clicar abre a thread (onOpenConversation com o run)', async () => {
  const { onOpenConversation } = setup()
  const conv = await screen.findByTestId('frota-conv-231')
  expect(conv).toHaveTextContent('Tela de resgate')
  expect(conv).toHaveTextContent('#231')
  fireEvent.click(conv)
  expect(onOpenConversation).toHaveBeenCalledWith(70) // latestRunId da issue 231
})

test('marca a conversa ATIVA (aria-current) pelo run selecionado', async () => {
  setup({ selectedRun: 70 })
  const conv = await screen.findByTestId('frota-conv-231')
  expect(conv).toHaveAttribute('aria-current', 'page')
  const other = screen.getByTestId('frota-conv-232')
  expect(other).not.toHaveAttribute('aria-current')
})

test('"Visão geral" dispara onOpenOverview e marca ativa quando nenhum run aberto', async () => {
  const { onOpenOverview } = setup({ execsActive: true, selectedRun: null })
  const ov = screen.getByTestId('frota-overview')
  expect(ov).toHaveAttribute('aria-current', 'page')
  fireEvent.click(ov)
  expect(onOpenOverview).toHaveBeenCalledOnce()
})

test('conversa que precisa de você tem indicador acessível', async () => {
  setup()
  await screen.findByTestId('frota-conv-232')
  expect(screen.getByRole('img', { name: 'precisa de você' })).toBeInTheDocument()
})
