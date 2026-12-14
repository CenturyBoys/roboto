import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ReposControl } from './ReposControl'

// stub de fetch: GET /repos devolve repos + token_set + transporte/ssh; PUT ecoa o body normalizado
// e captura-o; POST /repos/ssh-keygen devolve uma chave pública fixa (determinístico).
const PUB = 'ssh-ed25519 AAAAFAKEKEY roboto-fleet'
function stub(
  repos = ['acme/app'],
  def = 'acme/app',
  token_set = false,
  opts: { transport?: string; ssh_key_set?: boolean; ssh_public_key?: string } = {},
) {
  const put = vi.fn()
  const keygen = vi.fn()
  const transport = opts.transport ?? 'https'
  const ssh_public_key = opts.ssh_public_key ?? ''
  const ssh_key_set = opts.ssh_key_set ?? false
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/repos/ssh-keygen') && method === 'POST') {
        keygen()
        body = { public_key: PUB }
      } else if (url.endsWith('/repos') && method === 'GET') {
        body = {
          repos, default: def, token_set, transport, ssh_key_set, ssh_public_key,
          pending_restart: false,
        }
      } else if (url.endsWith('/repos') && method === 'PUT') {
        const sent = JSON.parse(String(init?.body)) as {
          repos: string[]
          default: string
          token?: string
          transport?: string
          ssh_private_key?: string
        }
        put(sent)
        body = {
          repos: sent.repos,
          default: sent.default,
          token_set: token_set || Boolean(sent.token),
          transport: sent.transport ?? transport,
          ssh_key_set: ssh_key_set || Boolean(sent.ssh_private_key),
          ssh_public_key,
          pending_restart: true,
        }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { put, keygen }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('renderiza os repos e o token_set', async () => {
  stub(['acme/app', 'acme/api'], 'acme/app', true)
  render(<ReposControl />)
  expect(await screen.findByText('acme/app')).toBeInTheDocument()
  expect(screen.getByText('acme/api')).toBeInTheDocument()
  expect(screen.getByText(/definido/)).toBeInTheDocument()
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

test('Salvar faz PUT com repos + default + transporte', async () => {
  const { put } = stub(['acme/app'], 'acme/app')
  render(<ReposControl />)
  await screen.findByText('acme/app')
  fireEvent.click(screen.getByRole('button', { name: 'Salvar' }))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({
      repos: ['acme/app'],
      default: 'acme/app',
      transport: 'https',
    }),
  )
})

test('o toggle de transporte renderiza e troca p/ SSH mostra o keygen', async () => {
  stub(['acme/app'])
  render(<ReposControl />)
  await screen.findByText('acme/app')
  // toggle presente (HTTPS ativo por default) + sem botão de keygen ainda.
  const ssh = screen.getByRole('button', { name: /SSH \(deploy key\)/ })
  expect(ssh).toHaveAttribute('aria-pressed', 'false')
  expect(screen.queryByRole('button', { name: /Gerar nova chave SSH/ })).not.toBeInTheDocument()
  fireEvent.click(ssh)
  expect(ssh).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: /Gerar nova chave SSH/ })).toBeInTheDocument()
})

test('gerar chave chama o keygen e renderiza a pública', async () => {
  const { keygen } = stub(['acme/app'])
  render(<ReposControl />)
  await screen.findByText('acme/app')
  fireEvent.click(screen.getByRole('button', { name: /SSH \(deploy key\)/ }))
  // sem chave ainda → o botão gera direto (sem confirm).
  fireEvent.click(screen.getByRole('button', { name: /Gerar nova chave SSH/ }))
  await waitFor(() => expect(keygen).toHaveBeenCalledTimes(1))
  // a pública retornada aparece no textarea readonly.
  expect(await screen.findByDisplayValue(PUB)).toBeInTheDocument()
})
