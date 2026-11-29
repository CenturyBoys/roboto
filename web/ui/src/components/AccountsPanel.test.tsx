import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AccountsPanel } from './AccountsPanel'

const DEFAULT_ACC = {
  id: 'openrouter',
  kind: 'openrouter',
  label: 'OpenRouter',
  base_url: 'https://openrouter.ai/api/v1',
  has_api_key: true,
  has_oauth_token: false,
  supports_gateway: true,
  supports_engine: false,
}

function stub() {
  const post = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/accounts') && method === 'GET') body = { accounts: [DEFAULT_ACC] }
      else if (url.endsWith('/accounts') && method === 'POST') {
        post(JSON.parse(String(init?.body)))
        body = {
          accounts: [
            DEFAULT_ACC,
            {
              id: 'max',
              kind: 'anthropic_subscription',
              label: 'Minha Max',
              base_url: 'https://api.anthropic.com',
              has_api_key: false,
              has_oauth_token: true,
              supports_gateway: false,
              supports_engine: true,
            },
          ],
        }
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

test('API key tem link "obter a chave"; assinatura tem o botão de login mágico', async () => {
  stub()
  render(<AccountsPanel />)
  // default do form = anthropic_api → link pro painel do provedor
  const link = await screen.findByText(/obter a chave em console\.anthropic\.com/)
  expect(link.closest('a')?.getAttribute('href')).toContain('console.anthropic.com')
  // clica no tile de assinatura → o caminho ÚNICO é o login mágico (sem terminal)
  fireEvent.click(screen.getByLabelText('Anthropic — assinatura (Max/Pro)'))
  expect(await screen.findByText('Conectar assinatura Claude')).toBeInTheDocument()
})

test('assinatura: colar token manual (avançado) salva como oauth_token', async () => {
  const post = stub()
  render(<AccountsPanel />)
  expect(await screen.findByText('OpenRouter')).toBeInTheDocument()

  fireEvent.change(screen.getByPlaceholderText(/id \(prefixo do modelo\)/), {
    target: { value: 'max' },
  })
  fireEvent.click(screen.getByLabelText('Anthropic — assinatura (Max/Pro)'))
  // abre o modo manual (fallback escondido) e cola o token
  fireEvent.click(await screen.findByText(/colar o token manualmente/))
  fireEvent.change(await screen.findByPlaceholderText(/cole o token/), {
    target: { value: 'oauth-xyz' },
  })
  fireEvent.click(screen.getByText('Salvar token'))

  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({
      id: 'max',
      kind: 'anthropic_subscription',
      label: '',
      oauth_token: 'oauth-xyz',
    }),
  )
  expect(await screen.findByText('Minha Max')).toBeInTheDocument()
})
