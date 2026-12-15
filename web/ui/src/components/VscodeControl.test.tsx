import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { VscodeControl } from './VscodeControl'

const URL = 'http://localhost:8089'

// stub de fetch: GET /vscode devolve o status; POST /vscode/start liga; POST /vscode/stop desliga.
// `running` = estado inicial do GET.
function stub(running = false) {
  const start = vi.fn()
  const stop = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = { running, url: URL }
      if (url.endsWith('/vscode/start') && method === 'POST') {
        start()
        body = { running: true, url: URL }
      } else if (url.endsWith('/vscode/stop') && method === 'POST') {
        stop()
        body = { running: false, url: URL }
      } else if (url.endsWith('/vscode') && method === 'GET') {
        body = { running, url: URL }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { start, stop }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('desligado: mostra status e Abrir fica desabilitado', async () => {
  stub(false)
  render(<VscodeControl />)
  expect(await screen.findByText('desligado')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Abrir' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Ligar' })).toBeEnabled()
})

test('Ligar chama POST /vscode/start e vira "ligado"', async () => {
  const { start } = stub(false)
  render(<VscodeControl />)
  fireEvent.click(await screen.findByRole('button', { name: 'Ligar' }))
  await waitFor(() => expect(start).toHaveBeenCalledTimes(1))
  // o status novo (running:true) reflete na UI
  expect(await screen.findByText('ligado')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Abrir' })).toBeEnabled()
})

test('ligado: Abrir abre a url numa nova aba', async () => {
  stub(true)
  const open = vi.fn()
  vi.stubGlobal('open', open)
  render(<VscodeControl />)
  fireEvent.click(await screen.findByRole('button', { name: 'Abrir' }))
  expect(open).toHaveBeenCalledWith(URL, '_blank')
})

test('Desligar chama POST /vscode/stop e vira "desligado"', async () => {
  const { stop } = stub(true)
  render(<VscodeControl />)
  fireEvent.click(await screen.findByRole('button', { name: 'Desligar' }))
  await waitFor(() => expect(stop).toHaveBeenCalledTimes(1))
  expect(await screen.findByText('desligado')).toBeInTheDocument()
})
