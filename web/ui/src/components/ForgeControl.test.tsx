import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ForgeControl } from './ForgeControl'

// stub de fetch: GET /forge devolve o seletor + a credencial git (token_set/transporte/ssh); PUT
// /forge ecoa o body e captura-o; POST /forge/ssh-keygen devolve uma chave pública fixa.
const PUB = 'ssh-ed25519 AAAAFAKEKEY roboto-fleet'
function stub(
  running = 'github',
  configured = ['github'],
  opts: { token_set?: boolean; transport?: string; ssh_key_set?: boolean; ssh_public_key?: string } = {},
) {
  const put = vi.fn()
  const keygen = vi.fn()
  const transport = opts.transport ?? 'https'
  const token_set = opts.token_set ?? false
  const ssh_key_set = opts.ssh_key_set ?? false
  const ssh_public_key = opts.ssh_public_key ?? ''
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/forge/ssh-keygen') && method === 'POST') {
        keygen()
        body = { public_key: PUB }
      } else if (url.endsWith('/forge') && method === 'GET') {
        body = {
          running,
          saved: running,
          options: ['github', 'gitlab'],
          configured,
          token_set,
          transport,
          ssh_key_set,
          ssh_public_key,
          pending_restart: false,
        }
      } else if (url.endsWith('/forge') && method === 'PUT') {
        const sent = JSON.parse(String(init?.body)) as {
          value: string
          token?: string
          transport?: string
          ssh_private_key?: string
        }
        put(sent)
        body = {
          running,
          saved: sent.value,
          options: ['github', 'gitlab'],
          configured,
          token_set: token_set || Boolean(sent.token),
          transport: sent.transport ?? transport,
          ssh_key_set: ssh_key_set || Boolean(sent.ssh_private_key),
          ssh_public_key,
          pending_restart: sent.value !== running,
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

// NB: 'GitHub'/'GitLab' também aparecem em <b> no parágrafo explicativo — por isso consultamos por
// ROLE de botão (nome acessível), não por texto cru, que casaria em 2 elementos.
test('mostra os 2 forges e GitLab fica desabilitado sem credencial', async () => {
  const { put } = stub('github') // configured = github → gitlab sem credencial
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
  const { put } = stub('github', ['github', 'gitlab'])
  render(<ForgeControl />)
  const gitlab = await screen.findByRole('button', { name: /GitLab/ })
  expect(gitlab).toBeEnabled()
  fireEvent.click(gitlab)
  await waitFor(() => expect(put).toHaveBeenCalledWith({ value: 'gitlab', transport: 'https' }))
})

test('token_set mostra status "Conectado" + dica no campo', async () => {
  stub('github', ['github'], { token_set: true })
  render(<ForgeControl />)
  await screen.findByRole('button', { name: /GitHub/ })
  // indicador persistente de credencial (feedback claro que o token está definido)
  expect(screen.getByText(/Conectado — token do GitHub definido/)).toBeInTheDocument()
})

test('Salvar credencial envia value + transporte pelo PUT /forge', async () => {
  const { put } = stub('github', ['github'])
  render(<ForgeControl />)
  await screen.findByRole('button', { name: /GitHub/ })
  fireEvent.click(screen.getByRole('button', { name: 'Salvar credencial' }))
  await waitFor(() => expect(put).toHaveBeenCalledWith({ value: 'github', transport: 'https' }))
})

test('o toggle de transporte renderiza e troca p/ SSH mostra o keygen', async () => {
  stub('github', ['github'])
  render(<ForgeControl />)
  await screen.findByRole('button', { name: /GitHub/ })
  // toggle presente (HTTPS ativo por default) + sem botão de keygen ainda.
  const ssh = screen.getByRole('button', { name: /SSH \(deploy key\)/ })
  expect(ssh).toHaveAttribute('aria-pressed', 'false')
  expect(screen.queryByRole('button', { name: /Gerar nova chave SSH/ })).not.toBeInTheDocument()
  fireEvent.click(ssh)
  expect(ssh).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: /Gerar nova chave SSH/ })).toBeInTheDocument()
})

test('gerar chave chama o keygen /forge/ssh-keygen e renderiza a pública', async () => {
  const { keygen } = stub('github', ['github'])
  render(<ForgeControl />)
  await screen.findByRole('button', { name: /GitHub/ })
  fireEvent.click(screen.getByRole('button', { name: /SSH \(deploy key\)/ }))
  // sem chave ainda → o botão gera direto (sem confirm).
  fireEvent.click(screen.getByRole('button', { name: /Gerar nova chave SSH/ }))
  await waitFor(() => expect(keygen).toHaveBeenCalledTimes(1))
  // a pública retornada aparece no textarea readonly.
  expect(await screen.findByDisplayValue(PUB)).toBeInTheDocument()
})
