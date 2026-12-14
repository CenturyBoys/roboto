import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ReposControl } from './ReposControl'

// stub de fetch: GET /repos devolve repos + default; PUT ecoa o body normalizado e captura-o. A
// credencial git (token + SSH) MIGROU pro card "Code forge" (ForgeControl) — não é mais testada aqui.
function stub(repos = ['acme/app'], def = 'acme/app') {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/repos') && method === 'GET') {
        body = { repos, default: def, pending_restart: false }
      } else if (url.endsWith('/repos') && method === 'PUT') {
        const sent = JSON.parse(String(init?.body)) as { repos: string[]; default: string }
        put(sent)
        body = { repos: sent.repos, default: sent.default, pending_restart: true }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { put }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('renderiza os repos', async () => {
  stub(['acme/app', 'acme/api'], 'acme/app')
  render(<ReposControl />)
  expect(await screen.findByText('acme/app')).toBeInTheDocument()
  expect(screen.getByText('acme/api')).toBeInTheDocument()
})

test('adicionar um repo pela origin atualiza a lista', async () => {
  stub(['acme/app'])
  render(<ReposControl />)
  await screen.findByText('acme/app')
  const input = screen.getByPlaceholderText(/cole a origin/)
  fireEvent.change(input, { target: { value: 'https://github.com/acme/api' } })
  fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
  // light-normalize no cliente tira a borda; o backend faz a autoritativa ao salvar.
  expect(await screen.findByText('https://github.com/acme/api')).toBeInTheDocument()
})

test('remover um repo tira da lista', async () => {
  stub(['acme/app', 'acme/api'], 'acme/app')
  render(<ReposControl />)
  await screen.findByText('acme/api')
  fireEvent.click(screen.getByRole('button', { name: 'Remover acme/api' }))
  await waitFor(() => expect(screen.queryByText('acme/api')).not.toBeInTheDocument())
  expect(screen.getByText('acme/app')).toBeInTheDocument()
})

test('Salvar faz PUT com repos + default', async () => {
  const { put } = stub(['acme/app'], 'acme/app')
  render(<ReposControl />)
  await screen.findByText('acme/app')
  fireEvent.click(screen.getByRole('button', { name: 'Salvar' }))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({ repos: ['acme/app'], default: 'acme/app' }),
  )
})
