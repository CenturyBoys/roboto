import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { EngineControl } from './EngineControl'

function stub(running = 'claude_code') {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      const options = ['claude_code', 'codex', 'aider', '']
      let body: unknown = {}
      if (url.endsWith('/engine') && method === 'GET') {
        body = { running, saved: running, options, pending_restart: false }
      } else if (url.endsWith('/engine') && method === 'PUT') {
        const value = JSON.parse(String(init?.body)).engine as string
        put({ engine: value })
        body = { running, saved: value, options, pending_restart: value !== running }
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

// 'Claude Code' aparece também no <b> do parágrafo → consultamos por ROLE de botão.
test('mostra os motores e troca o selecionado', async () => {
  const put = stub('claude_code')
  render(<EngineControl />)
  expect(await screen.findByRole('button', { name: /Claude Code/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Codex/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Aider/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Sem motor/ })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /Aider/ }))
  await waitFor(() => expect(put).toHaveBeenCalledWith({ engine: 'aider' }))
})

test('selecionar "Sem motor" envia engine vazio', async () => {
  const put = stub('claude_code')
  render(<EngineControl />)
  fireEvent.click(await screen.findByRole('button', { name: /Sem motor/ }))
  await waitFor(() => expect(put).toHaveBeenCalledWith({ engine: '' }))
})
