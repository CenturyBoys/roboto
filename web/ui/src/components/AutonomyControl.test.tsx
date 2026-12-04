import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AutonomyControl } from './AutonomyControl'

function stub() {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/healthz')) body = { ok: true, mode: 'running', engine: '', autonomy: 'free' }
      else if (url.endsWith('/autonomy') && method === 'PUT') {
        put(JSON.parse(String(init?.body)))
        body = { autonomy: 'careful' }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return put
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('mostra os 3 níveis e troca a autonomia', async () => {
  const put = stub()
  render(<AutonomyControl />)
  // os 3 níveis aparecem
  expect(await screen.findByText('Cauteloso')).toBeInTheDocument()
  expect(screen.getByText('Normal')).toBeInTheDocument()
  expect(screen.getByText('Livre')).toBeInTheDocument()
  // clica em "Cauteloso" → PUT /autonomy com o nível
  fireEvent.click(screen.getByText('Cauteloso'))
  await waitFor(() => expect(put).toHaveBeenCalledWith({ level: 'careful' }))
})
