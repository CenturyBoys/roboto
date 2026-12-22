import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { DorGate } from './DorGate'
import type { Dor } from '@/types'

// stub de fetch do balcão de DoR (#455). Captura os POSTs disparados p/ asserção e serve respostas
// canônicas p/ readiness/proposal. Mantém determinístico (sem rede, sem timers reais).
function stub() {
  const calls: { url: string; method: string }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      calls.push({ url, method })
      let body: unknown = {}
      if (url.includes('/refine-engine') && method === 'POST') body = { run_id: 42 }
      else if (url.includes('/implement') && method === 'POST') body = { run_id: 43 }
      else if (url.includes('/readiness') && method === 'GET')
        body = { ready: false, missing: ["seção 'DoD'"], blockers: [], has_pending_proposal: false }
      else if (url.includes('/proposal')) return new Response('nope', { status: 404 })
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { calls }
}

const DOR_OK: Dor = { ready: true, missing: [] }
const DOR_BAD: Dor = { ready: false, missing: ["seção 'Contexto'", "seção 'DoD'"] }

function renderGate(dor: Dor) {
  const onDispatchRun = vi.fn()
  const onRefreshIssue = vi.fn()
  render(
    <DorGate
      number={7}
      dor={dor}
      autonomy="normal"
      onDispatchRun={onDispatchRun}
      onRefreshIssue={onRefreshIssue}
    />,
  )
  return { onDispatchRun, onRefreshIssue }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('dor_reprovado: mostra "Refinar primeiro", checklist do que falta e Implementar desabilitado', () => {
  stub()
  renderGate(DOR_BAD)
  expect(screen.getByText(/DoR incompleto/)).toBeInTheDocument()
  // checklist das seções que faltam (strings do backend, só 1ª letra maiúscula).
  expect(screen.getByText(/Seção 'Contexto'/)).toBeInTheDocument()
  expect(screen.getByText(/Seção 'DoD'/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Refinar primeiro' })).toBeEnabled()
  const impl = screen.getByRole('button', { name: 'Implementar' })
  expect(impl).toBeDisabled()
  expect(impl).toHaveAttribute('title', 'Complete o DoR antes de implementar.')
})

test('dor_aprovado: mostra Implementar habilitado + "Refinar de novo"', () => {
  stub()
  renderGate(DOR_OK)
  expect(screen.getByText(/Pronto para implementar/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Implementar' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Refinar de novo' })).toBeInTheDocument()
})

test('clicar "Refinar primeiro" dispara POST /issues/7/refine-engine', async () => {
  const { calls } = stub()
  const { onDispatchRun } = renderGate(DOR_BAD)
  fireEvent.click(screen.getByRole('button', { name: 'Refinar primeiro' }))
  await waitFor(() =>
    expect(calls.some((c) => c.url.includes('/issues/7/refine-engine') && c.method === 'POST')).toBe(
      true,
    ),
  )
  expect(onDispatchRun).toHaveBeenCalledWith(42)
})

test('clicar Implementar (issue pronta) confirma e dispara POST /issues/7/implement', async () => {
  const { calls } = stub()
  const { onDispatchRun } = renderGate(DOR_OK)
  fireEvent.click(screen.getByRole('button', { name: 'Implementar' }))
  // abre o confirm (D7): o POST só sai após confirmar na modal.
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/Implementar a issue #7\?/)).toBeInTheDocument()
  expect(calls.some((c) => c.url.includes('/implement'))).toBe(false)
  fireEvent.click(within(dialog).getByRole('button', { name: 'Implementar' }))
  await waitFor(() =>
    expect(calls.some((c) => c.url.includes('/issues/7/implement') && c.method === 'POST')).toBe(
      true,
    ),
  )
  expect(onDispatchRun).toHaveBeenCalledWith(43)
})

// STANDALONE (ExecDetail, #455): sem `dor`/`autonomy`/callbacks — o balcão se auto-abastece pelo
// `number` (getReadiness) e mostra o estado certo. O stub devolve ready:false → dor_reprovado.
test('só com `number`: auto-busca a prontidão (getReadiness) e mostra o estado derivado', async () => {
  const { calls } = stub()
  render(<DorGate number={7} />)
  // enquanto a prontidão não chega, mostra o estado de carregamento (sem 2ª fonte de verdade).
  expect(screen.getByText(/Verificando a prontidão/)).toBeInTheDocument()
  // após o self-fetch, entra em dor_reprovado com o checklist do que falta (stub: seção 'DoD').
  expect(await screen.findByText(/DoR incompleto/)).toBeInTheDocument()
  expect(screen.getByText(/Seção 'DoD'/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Refinar primeiro' })).toBeEnabled()
  // de fato buscou a prontidão (GET) e a saúde (autonomia) a partir do número.
  expect(calls.some((c) => c.url.includes('/issues/7/readiness') && c.method === 'GET')).toBe(true)
  expect(calls.some((c) => c.url.includes('/healthz') && c.method === 'GET')).toBe(true)
})
