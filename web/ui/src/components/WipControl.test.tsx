import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { WipControl } from './WipControl'

function stub(current = 0) {
  const post = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/healthz'))
        body = { ok: true, mode: 'running', engine: '', autonomy: 'free', wip_limit: current }
      else if (url.endsWith('/wip') && method === 'POST') {
        const sent = JSON.parse(String(init?.body)) as { wip_limit: number }
        post(sent)
        body = { wip_limit: sent.wip_limit }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return post
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('mostra os presets com ícones e destaca o atual', async () => {
  stub(0) // sem limite
  render(<WipControl />)
  expect(await screen.findByText('Sequencial')).toBeInTheDocument()
  expect(screen.getByText('Paralelo')).toBeInTheDocument()
  const semLimite = screen.getByText('Sem limite').closest('button')!
  // o atual (0 = sem limite) vem destacado (aria-pressed)
  await waitFor(() => expect(semLimite.getAttribute('aria-pressed')).toBe('true'))
})

test('clicar no preset Sequencial posta wip_limit=1', async () => {
  const post = stub(0)
  render(<WipControl />)
  fireEvent.click(await screen.findByText('Sequencial'))
  await waitFor(() => expect(post).toHaveBeenCalledWith({ wip_limit: 1 }))
})

test('valor exato (N) posta o número digitado', async () => {
  const post = stub(0)
  render(<WipControl />)
  await screen.findByText('Sequencial')
  fireEvent.change(screen.getByLabelText('Valor exato (N)'), { target: { value: '3' } })
  fireEvent.click(screen.getByText('Definir'))
  await waitFor(() => expect(post).toHaveBeenCalledWith({ wip_limit: 3 }))
})
