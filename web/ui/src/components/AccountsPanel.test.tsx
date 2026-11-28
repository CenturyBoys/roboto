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

test('mostra link de "obter a chave" (API key) e copiar-comando (assinatura)', async () => {
  stub()
  render(<AccountsPanel />)
  // default do form = anthropic_api → link pro painel do provedor
  const link = await screen.findByText(/obter a chave em console\.anthropic\.com/)
  expect(link.closest('a')?.getAttribute('href')).toContain('console.anthropic.com')
  // clica no tile de assinatura → vira botão de copiar o comando (não há OAuth por link)
  fireEvent.click(screen.getByLabelText('Anthropic — assinatura (Max/Pro)'))
  expect(await screen.findByText(/copiar: claude setup-token/)).toBeInTheDocument()
})

test('lista a conta default e adiciona uma assinatura colando o token', async () => {
  const post = stub()
  render(<AccountsPanel />)
  // a default aparece e não é editável/removível
  expect(await screen.findByText('OpenRouter')).toBeInTheDocument()

  // preenche o formulário de nova conta (assinatura Anthropic)
  fireEvent.change(screen.getByPlaceholderText(/id \(prefixo do modelo\)/), {
    target: { value: 'max' },
  })
  fireEvent.click(screen.getByLabelText('Anthropic — assinatura (Max/Pro)'))
  fireEvent.change(await screen.findByPlaceholderText(/cole o token/), {
    target: { value: 'oauth-xyz' },
  })
  fireEvent.click(screen.getByText('Adicionar'))

  // POST manda o token no campo oauth_token (não api_key)
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({
      id: 'max',
      kind: 'anthropic_subscription',
      label: '',
      oauth_token: 'oauth-xyz',
    }),
  )
  // a conta nova aparece marcada como "só motor"
  expect(await screen.findByText('Minha Max')).toBeInTheDocument()
})
