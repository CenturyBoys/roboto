import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ForgeControl } from './ForgeControl'

function stub(running = 'github', configured = ['github']) {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/forge') && method === 'GET') {
        body = {
          running,
          saved: running,
          options: ['github', 'gitlab'],
          configured,
          pending_restart: false,
        }
      } else if (url.endsWith('/forge') && method === 'PUT') {
        const value = JSON.parse(String(init?.body)).value as string
        put({ value })
        body = {
          running,
          saved: value,
          options: ['github', 'gitlab'],
          configured,
          pending_restart: value !== running,
        }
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

// NB: 'GitHub'/'GitLab' também aparecem em <b> no parágrafo explicativo — por isso consultamos por
// ROLE de botão (nome acessível), não por texto cru, que casaria em 2 elementos.
test('mostra os 2 forges e GitLab fica desabilitado sem credencial', async () => {
  const put = stub('github') // configured = github → gitlab sem credencial
  render(<ForgeControl />)
  expect(await screen.findByRole('button', { name: /GitHub/ })).toBeInTheDocument()
  const gitlab = screen.getByRole('button', { name: /GitLab/ })
  expect(gitlab).toBeDisabled()
  expect(gitlab).not.toHaveAttribute('aria-pressed')
  // click num disabled não chama a API
  fireEvent.click(gitlab)
  expect(put).not.toHaveBeenCalled()
})

test('GitLab configurado fica habilitado e troca', async () => {
  // gitlab em `configured` (credencial presente) → selecionável.
  const put = stub('github', ['github', 'gitlab'])
  render(<ForgeControl />)
  const gitlab = await screen.findByRole('button', { name: /GitLab/ })
  expect(gitlab).toBeEnabled()
  fireEvent.click(gitlab)
  await waitFor(() => expect(put).toHaveBeenCalledWith({ value: 'gitlab' }))
})
