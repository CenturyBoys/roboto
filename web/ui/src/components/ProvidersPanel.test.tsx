import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ProvidersPanel } from './ProvidersPanel'

const DEFAULT_ACC = {
  id: 'openrouter', kind: 'openrouter', label: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1',
  has_api_key: true, has_oauth_token: false, supports_gateway: true, supports_engine: true,
  blocked: false, use_gateway: true, use_engine: true, enabled_gateway: true, enabled_engine: true,
}
const ANTHROPIC = {
  id: 'anthropic', kind: 'anthropic_api', label: 'Anthropic', base_url: 'https://api.anthropic.com',
  has_api_key: true, has_oauth_token: false, supports_gateway: true, supports_engine: true,
  blocked: false, use_gateway: true, use_engine: true, enabled_gateway: true, enabled_engine: true,
}
const STAGES = [
  { key: 'CHEAP_MODEL', label: 'Breakdown / refino / chat', default: 'qwen/qwen-2.5-72b', value: '', effective: 'qwen/qwen-2.5-72b', live: true, scope: 'gateway' },
  { key: 'FRONTIER_MODEL', label: 'Geração forte', default: 'claude', value: 'anthropic,claude-sonnet', effective: 'anthropic,claude-sonnet', live: true, scope: 'gateway' },
  { key: 'ROBOTO_ENGINE_MODEL', label: 'Implementação', default: '', value: '', effective: '', live: true, scope: 'engine' },
]

const ENGINE = { running: 'claude_code', saved: 'claude_code', options: ['claude_code', 'codex', 'aider', ''], pending_restart: false }

function stub(catalog: Record<string, string[]> = {}) {
  const post = vi.fn()
  const put = vi.fn()
  const engine = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/accounts') && method === 'GET') body = { accounts: [DEFAULT_ACC, ANTHROPIC] }
      else if (url.endsWith('/accounts') && method === 'POST') {
        post(JSON.parse(String(init?.body)))
        body = { accounts: [DEFAULT_ACC, ANTHROPIC] }
      } else if (url.endsWith('/models/catalog') && method === 'GET') body = { catalog }
      else if (url.endsWith('/models') && method === 'GET') body = { stages: STAGES }
      else if (url.endsWith('/models') && method === 'PUT') {
        put(JSON.parse(String(init?.body)))
        body = { stages: STAGES.map((s) => (s.key === 'FRONTIER_MODEL' ? { ...s, value: 'anthropic,claude-x', effective: 'anthropic,claude-x' } : s)) }
      } else if (url.endsWith('/engine') && method === 'GET') body = ENGINE
      else if (url.endsWith('/engine') && method === 'PUT') {
        const saved = String(JSON.parse(String(init?.body)).engine)
        engine(saved)
        body = { ...ENGINE, saved, pending_restart: saved !== ENGINE.running }
      }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }),
  )
  return { post, put, engine }
}

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  localStorage.removeItem('providers.collapsed')
})
afterEach(() => vi.unstubAllGlobals())

// Expande a seção de um provedor pelo header (começa recolhida por padrão).
async function expandSection(name: string) {
  const header = (await screen.findByText(name)).closest('section') as HTMLElement
  fireEvent.click(within(header).getByLabelText('expandir'))
  return header
}

test('agrupa por provedor e mostra o card da conta com o id como prefixo', async () => {
  stub()
  render(<ProvidersPanel />)
  // os 3 provedores em ordem fixa viram seções (nome aparece no header)
  expect((await screen.findAllByText('Anthropic')).length).toBeGreaterThan(0)
  expect((await screen.findAllByText('OpenRouter')).length).toBeGreaterThan(0)
  // expandindo o Anthropic, o id (prefixo do modelo) aparece no card
  await expandSection('Anthropic')
  expect((await screen.findAllByText('anthropic')).length).toBeGreaterThan(0)
})

test('as seções começam recolhidas por padrão (tela informativa por badges)', async () => {
  stub()
  render(<ProvidersPanel />)
  // header carregou, mas o conteúdo (toggle "Bloquear conta") NÃO está visível (recolhido)
  expect((await screen.findAllByText('Anthropic')).length).toBeGreaterThan(0)
  expect(screen.queryByText('🔒 Bloquear conta')).toBeNull()
  // todo provedor mostra o botão "expandir" (seta ▸)
  expect((await screen.findAllByLabelText('expandir')).length).toBe(3)
})

test('o filtro restringe as seções visíveis e auto-expande a que casou', async () => {
  stub()
  render(<ProvidersPanel />)
  await screen.findByLabelText('filtrar provedores')
  fireEvent.change(screen.getByLabelText('filtrar provedores'), { target: { value: 'anthropic' } })
  // só Anthropic sobra como seção (OpenAI/OpenRouter somem)
  await waitFor(() => expect(screen.queryByText('OpenAI')).toBeNull())
  expect((await screen.findAllByText('Anthropic')).length).toBeGreaterThan(0)
  // casou e auto-expandiu → o conteúdo da seção aparece sem clicar
  expect(await screen.findByText('🔒 Bloquear conta')).toBeTruthy()
  // limpar o filtro volta ao default recolhido
  fireEvent.click(screen.getByLabelText('limpar filtro'))
  await waitFor(() => expect(screen.queryByText('🔒 Bloquear conta')).toBeNull())
  expect((await screen.findAllByLabelText('expandir')).length).toBe(3)
})

test('o combobox de modelo mostra sugestões e ainda aceita texto livre', async () => {
  const { put } = stub()
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  const input = (await screen.findByDisplayValue('claude-sonnet')) as HTMLInputElement
  // limpar e focar abre o dropdown com as sugestões curadas da Anthropic
  fireEvent.change(input, { target: { value: '' } })
  fireEvent.focus(input)
  expect(await screen.findByText('claude-opus-4-8')).toBeTruthy()
  // digitar filtra as sugestões (substring)
  fireEvent.change(input, { target: { value: 'haiku' } })
  expect(await screen.findByText('claude-haiku-4-5')).toBeTruthy()
  expect(screen.queryByText('claude-opus-4-8')).toBeNull()
  // texto livre (id desconhecido) continua valendo → aplica ao vivo manda o que foi digitado
  fireEvent.change(input, { target: { value: 'claude-x' } })
  fireEvent.click(await screen.findByText('Aplicar ao vivo'))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({ updates: { FRONTIER_MODEL: 'anthropic,claude-x' } }),
  )
})

test('o combobox usa o catálogo AO VIVO do provedor quando disponível (em vez do curado)', async () => {
  // catálogo ao vivo da Anthropic traz um id que NÃO está na lista curada → deve aparecer no dropdown
  stub({ anthropic: ['claude-from-catalog', 'claude-opus-4-8'] })
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  const input = (await screen.findByDisplayValue('claude-sonnet')) as HTMLInputElement
  fireEvent.change(input, { target: { value: '' } })
  fireEvent.focus(input)
  // o id vindo SÓ do catálogo ao vivo aparece (prova que a lista veio do /models/catalog)
  expect(await screen.findByText('claude-from-catalog')).toBeTruthy()
})

test('seletor de vigente mostra a conta em uso e re-roteia o papel ao aplicar', async () => {
  const { put } = stub()
  render(<ProvidersPanel />)
  // NÃO existe mais o menu de motor-binário
  await screen.findByText('Provedores')
  expect(screen.queryByLabelText('motor de código (CLI)')).toBeNull()
  // Motor: vigente = openrouter (etapa engine no default); mostra o CLI em execução
  const motor = (await screen.findByLabelText('conta vigente do Motor')) as HTMLSelectElement
  expect(motor.value).toBe('openrouter')
  expect(screen.getByText(/Claude Code/)).toBeTruthy()
  // Gateway também tem seu seletor de vigente
  expect(await screen.findByLabelText('conta vigente do Gateway')).toBeTruthy()
  // trocar o vigente do Motor p/ anthropic re-roteia a etapa (rascunho) → Aplicar faz o PUT
  fireEvent.change(motor, { target: { value: 'anthropic' } })
  fireEvent.click(await screen.findByText('Aplicar ao vivo'))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({ updates: { ROBOTO_ENGINE_MODEL: 'anthropic,' } }),
  )
})

test('menu ⋯ da conta → Remover pede confirmação (não deleta direto)', async () => {
  const user = userEvent.setup()
  stub()
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  await user.click(await screen.findByLabelText('ações da conta'))
  await user.click(await screen.findByText('Remover'))
  // não deleta na hora — mostra o confirmar inline (safety)
  expect(await screen.findByText('confirmar')).toBeInTheDocument()
})

test('bloquear uma conta faz POST com blocked=true', async () => {
  const { post } = stub()
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  fireEvent.click(await screen.findByText('🔒 Bloquear conta'))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({ id: 'anthropic', kind: 'anthropic_api', blocked: 'true' }),
  )
})

test('desligar o papel Motor faz POST com use_engine=false', async () => {
  const { post } = stub()
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  // anthropic é capaz de motor e está ligado → o switch tem aria-label "Motor: ligado"
  fireEvent.click(await screen.findByLabelText('Motor: ligado'))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({ id: 'anthropic', kind: 'anthropic_api', use_engine: 'false' }),
  )
})

test('editar o modelo de uma regra e aplicar ao vivo faz PUT só da chave alterada', async () => {
  const { put } = stub()
  render(<ProvidersPanel />)
  await expandSection('Anthropic')
  // a etapa FRONTIER roteia pra anthropic → combobox com o model part "claude-sonnet"
  const input = (await screen.findByDisplayValue('claude-sonnet')) as HTMLInputElement
  fireEvent.change(input, { target: { value: 'claude-x' } })
  fireEvent.click(await screen.findByText('Aplicar ao vivo'))
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({ updates: { FRONTIER_MODEL: 'anthropic,claude-x' } }),
  )
})
