import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ExecDetail } from './ExecDetail'

const DETAIL = {
  execution: {
    id: 21,
    issue_id: '231',
    agent: 'impl',
    state: 'failed',
    attempt: 1,
    repo: 'arenavalendo/main',
    created_at: '2026-11-03T12:00:00+00:00',
  },
  sessions: [],
  interactions: [],
  cost: { tokens: 1000, cost_usd: 0.045 },
  tool_usage: {
    total: 0,
    by_category: { semantic: 0, read_full: 0, search: 0, edit: 0, shell: 0, other: 0 },
    efficiency: null,
  },
  risk: { level: 'baixo', reasons: [] },
  live: false,
  secret_blocked: true,
  secret_paths: ['src/lib/firebase.ts'],
}

let posted: string[] = []
let fetchedEvents = false // vira true quando o feed da issue (/events) é (re)buscado

beforeEach(() => {
  posted = []
  fetchedEvents = false
  localStorage.setItem('rtok', 't')
  vi.stubGlobal('confirm', () => true)
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST') posted.push(url)
      const u = String(url)
      if (u.endsWith('/events') && posted.some((p) => p.endsWith('/allow-secret'))) {
        fetchedEvents = true // feed recarregado DEPOIS da liberação
      }
      const body = u.endsWith('/allow-secret')
        ? { id: 21, state: 'queued' }
        : u.endsWith('/events')
          ? { events: [], phases: {} }
          : /\/issues\/\d+$/.test(u) // getIssue (card de cabeçalho): título+descrição
            ? { number: 231, title: 'Tela de resgate', body: 'Descrição da issue 231.', dor: {} }
            : DETAIL
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

test('secret_blocked: o balão de liberação vive na timeline (não no header) e mostra os caminhos', async () => {
  render(<ExecDetail id={21} onBack={() => {}} onOpenRun={() => {}} />)
  // o balão renderiza DENTRO do footer da timeline (parte da conversa), não como painel no header
  const alert = await screen.findByTestId('exec-secret-alert')
  expect(alert).toHaveTextContent('secret-scan barrou o push')
  // #455: o(s) arquivo(s) barrado(s) aparecem no balão (um caminho não é segredo)
  expect(screen.getByTestId('exec-secret-paths')).toHaveTextContent('src/lib/firebase.ts')
})

test('secret_blocked: liberar posta /allow-secret e recarrega o feed', async () => {
  render(<ExecDetail id={21} onBack={() => {}} onOpenRun={() => {}} />)
  fireEvent.click(await screen.findByTestId('exec-allow-secret')) // abre o diálogo de confirmação
  fireEvent.click(await screen.findByText('Liberar push')) // confirma a ação auditada
  await waitFor(() => expect(posted.some((u) => u.endsWith('/executions/21/allow-secret'))).toBe(true))
  // recarrega o feed após liberar (o evento 🔓 + o run reenfileirado entram na conversa)
  await waitFor(() => expect(fetchedEvents).toBe(true))
})

test('não mostra o balão quando não é secret_blocked', async () => {
  DETAIL.secret_blocked = false
  render(<ExecDetail id={21} onBack={() => {}} onOpenRun={() => {}} />)
  await screen.findByLabelText('voltar') // montou
  expect(screen.queryByTestId('exec-allow-secret')).toBeNull()
  DETAIL.secret_blocked = true // restaura p/ outros testes
})

test('mostra o card de cabeçalho da issue (título + descrição) no topo da thread (#388)', async () => {
  render(<ExecDetail id={21} onBack={() => {}} onOpenRun={() => {}} />)
  const card = await screen.findByTestId('issue-header-card')
  expect(card).toHaveTextContent('Tela de resgate')
  expect(card).toHaveTextContent('Descrição da issue 231.')
  // link pro GitHub da issue
  const link = screen.getByRole('link', { name: /#231/ })
  expect(link).toHaveAttribute('href', 'https://github.com/arenavalendo/main/issues/231')
})

test('"ver descrição completa" abre a descrição numa TELA própria (overlay), não inline', async () => {
  render(<ExecDetail id={21} onBack={() => {}} onOpenRun={() => {}} />)
  await screen.findByTestId('issue-header-card')
  expect(screen.queryByRole('dialog')).toBeNull() // fechado por default
  fireEvent.click(screen.getByText(/ver descrição completa/))
  const dialog = await screen.findByRole('dialog') // Radix Dialog (foco preso, Esc, aria-modal)
  expect(dialog).toHaveTextContent('Descrição da issue 231.')
  fireEvent.keyDown(dialog, { key: 'Escape' }) // Esc fecha (ganho do Dialog acessível)
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})
