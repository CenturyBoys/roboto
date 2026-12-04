import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ProvidersPanel } from './ProvidersPanel'

const DEFAULT_ACC = {
  id: 'openrouter', kind: 'openrouter', label: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1',
  has_api_key: true, has_oauth_token: false, supports_gateway: true, supports_engine: false,
  blocked: false, use_gateway: true, use_engine: true, enabled_gateway: true, enabled_engine: false,
}
const ANTHROPIC = {
  id: 'anthropic', kind: 'anthropic_api', label: 'Anthropic', base_url: 'https://api.anthropic.com',
  has_api_key: true, has_oauth_token: false, supports_gateway: true, supports_engine: true,
  blocked: false, use_gateway: true, use_engine: true, enabled_gateway: true, enabled_engine: true,
}
const STAGES = [
  { key: 'CHEAP_MODEL', label: 'Breakdown / refino / chat', default: 'qwen/qwen-2.5-72b', value: '', effective: 'qwen/qwen-2.5-72b', live: true, scope: 'gateway' },
  { key: 'FRONTIER_MODEL', label: 'Geração forte', default: 'claude', value: 'anthropic,claude-sonnet', effective: 'anthropic,claude-sonnet', live: true, scope: 'gateway' },
]

function stub() {
  const post = vi.fn()
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/accounts') && method === 'GET') body = { accounts: [DEFAULT_ACC, ANTHROPIC] }
      else if (url.endsWith('/accounts') && method === 'POST') {
        post(JSON.parse(String(init?.body)))
        body = { accounts: [DEFAULT_ACC, ANTHROPIC] }
      } else if (url.endsWith('/models') && method === 'GET') body = { stages: STAGES }
      else if (url.endsWith('/models') && method === 'PUT') {
        put(JSON.parse(String(init?.body)))
        body = { stages: STAGES.map((s) => (s.key === 'FRONTIER_MODEL' ? { ...s, value: 'anthropic,claude-x', effective: 'anthropic,claude-x' } : s)) }
      }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }),
  )
  return { post, put }
}

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  localStorage.removeItem('providers.collapsed')
})
afterEach(() => vi.unstubAllGlobals())

test('agrupa por provedor e mostra o card da conta com o id como prefixo', async () => {
  stub()
  render(<ProvidersPanel />)
  // os 3 provedores em ordem fixa viram seções (nome aparece no header; também no label da conta)
  expect((await screen.findAllByText('Anthropic')).length).toBeGreaterThan(0)
  expect((await screen.findAllByText('OpenRouter')).length).toBeGreaterThan(0)
  // o id (prefixo do modelo) aparece (no card e como opção de conta na regra)
  expect((await screen.findAllByText('anthropic')).length).toBeGreaterThan(0)
})

test('bloquear uma conta faz POST com blocked=true', async () => {
  const { post } = stub()
  render(<ProvidersPanel />)
  fireEvent.click(await screen.findByText('🔒 Bloquear conta'))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({ id: 'anthropic', kind: 'anthropic_api', blocked: 'true' }),
  )
})

test('desligar o papel Motor faz POST com use_engine=false', async () => {
  const { post } = stub()
  render(<ProvidersPanel />)
  // anthropic é capaz de motor e está ligado → o switch tem aria-label "Motor: ligado"
  fireEvent.click(await screen.findByLabelText('Motor: ligado'))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({ id: 'anthropic', kind: 'anthropic_api', use_engine: 'false' }),
  )
})

test('editar o modelo de uma regra e aplicar ao vivo faz PUT só da chave alterada', async () => {
  const { put } = stub()
  render(<ProvidersPanel />)
  // a etapa FRONTIER roteia pra anthropic → input com o model part "claude-sonnet"
  const input = (await screen.findByDisplayValue('claude-sonnet')) as HTMLInputElement
  fireEvent.change(input, { target: { value: 'claude-x' } })
  fireEvent.click(await screen.findByText('Aplicar ao vivo'))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({ updates: { FRONTIER_MODEL: 'anthropic,claude-x' } }),
  )
})
