import { expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { Sidebar, type HealthState } from './Sidebar'
import type { Connection } from '@/lib/connections'

const CONNS: Connection[] = [
  { id: 'local', label: 'este servidor', url: '', token: 't' },
  { id: 'arena', label: 'arena prod', url: 'https://arena.nextia.app.br', token: 'x' },
]
const HEALTH: Record<string, HealthState> = { local: 'ok', arena: 'down' }

function renderSidebar(over: Partial<Parameters<typeof Sidebar>[0]> = {}) {
  const props = {
    connections: CONNS,
    activeId: 'local',
    health: HEALTH,
    view: 'execs' as const,
    pendingCount: 0,
    token: 't',
    canInstall: false,
    onSwitch: vi.fn(),
    onConnect: vi.fn(),
    onRemove: vi.fn(),
    onNavigate: vi.fn(),
    onSaveToken: vi.fn(),
    onInstall: vi.fn(),
    ...over,
  }
  render(<Sidebar {...props} />)
  return props
}

test('lista os agentes conectados com host e marca o ativo', () => {
  renderSidebar()
  expect(screen.getByText('este servidor')).toBeInTheDocument()
  expect(screen.getByText('arena prod')).toBeInTheDocument()
  expect(screen.getByText(/arena\.nextia\.app\.br · offline/)).toBeInTheDocument()
  // a11y: o ativo é aria-current="page"; o inativo OMITE o atributo (não "false")
  expect(screen.getByTestId('agent-local')).toHaveAttribute('aria-current', 'page')
  expect(screen.getByTestId('agent-arena')).not.toHaveAttribute('aria-current')
})

test('"+ conectar" dispara onConnect', () => {
  const { onConnect } = renderSidebar()
  fireEvent.click(screen.getByTestId('connect-open'))
  expect(onConnect).toHaveBeenCalledOnce()
})

test('trocar de agente dispara onSwitch com o id', () => {
  const { onSwitch } = renderSidebar()
  fireEvent.click(screen.getByTestId('agent-arena'))
  expect(onSwitch).toHaveBeenCalledWith('arena')
})

test('clicar numa view dispara onNavigate', () => {
  const { onNavigate } = renderSidebar()
  fireEvent.click(screen.getByTestId('nav-interactions'))
  expect(onNavigate).toHaveBeenCalledWith('interactions')
})

test('badge de Interações só aparece quando há pendências', () => {
  const { unmount } = render(
    <Sidebar
      connections={CONNS}
      activeId="local"
      health={HEALTH}
      view="execs"
      pendingCount={0}
      token="t"
      canInstall={false}
      onSwitch={vi.fn()}
      onConnect={vi.fn()}
      onRemove={vi.fn()}
      onNavigate={vi.fn()}
      onSaveToken={vi.fn()}
      onInstall={vi.fn()}
    />,
  )
  expect(screen.getByTestId('nav-interactions')).not.toHaveTextContent('3')
  unmount()
  renderSidebar({ pendingCount: 3 })
  expect(screen.getByTestId('nav-interactions')).toHaveTextContent('3')
})

test('remover dispara onRemove com o id certo', () => {
  const { onRemove } = renderSidebar()
  fireEvent.click(screen.getByTestId('agent-remove-arena'))
  expect(onRemove).toHaveBeenCalledWith('arena')
})
