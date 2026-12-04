import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MapaPanel } from './MapaPanel'
import { ToastProvider } from './ui/toast'

const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { 'content-type': 'application/json' } })

const TREE = {
  repo: 'arenavalendo/main',
  nodes: [{ number: 42, title: 'Uma issue', labels: [], is_epic: false, state: 'open' }],
  edges: [],
  has_cycle: false,
}
const PRS = { repo: 'arenavalendo/main', prs: [{ number: 199, title: 'Implementar quórum', author: 'dev1' }] }

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  localStorage.removeItem('mapa.tab')
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = String(url)
      if (u.endsWith('/issues/tree')) return json(TREE)
      if (u.endsWith('/prs')) return json(PRS)
      return json({})
    }),
  )
})
afterEach(() => vi.unstubAllGlobals())

const renderPanel = (initialTab?: 'mapa' | 'prs') =>
  render(
    <ToastProvider>
      <MapaPanel onSelect={() => {}} onOpenExec={() => {}} initialTab={initialTab} />
    </ToastProvider>,
  )

test('abre na aba Mapa e mostra o nó da issue; badge conta os PRs abertos', async () => {
  renderPanel()
  // nó do mapa visível
  expect(await screen.findByText('#42')).toBeInTheDocument()
  // badge da aba de PRs reflete a contagem
  expect(await screen.findByText(/PRs abertos \(1\)/)).toBeInTheDocument()
})

test('clicar na aba PRs mostra a lista de PRs (funcionalidade do Revisar PR)', async () => {
  const user = userEvent.setup()
  renderPanel()
  // userEvent dispara a sequência real de ponteiro/foco que o Radix Tabs escuta (fireEvent.click não)
  await user.click(await screen.findByRole('tab', { name: /PRs abertos/ }))
  // o painel ReviewPr lista o PR aberto
  expect(await screen.findByText(/Implementar quórum/)).toBeInTheDocument()
})

test('initialTab=prs abre direto na aba de PRs (compat deep-link reviewpr)', async () => {
  renderPanel('prs')
  expect(await screen.findByText(/Implementar quórum/)).toBeInTheDocument()
})
