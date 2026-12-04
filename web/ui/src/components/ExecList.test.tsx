import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ExecList } from './ExecList'

let urls: string[] = []

const run = {
  id: 1, tenant: 'acme', repo: 'acme/app', issue_id: '7', agent: 'impl',
  state: 'running', attempt: 0, created_at: '', updated_at: '',
}

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  urls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      urls.push(String(url))
      return new Response(JSON.stringify({ executions: [run] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

test('renderiza a execução (card no mobile + linha na tabela) com o estado', async () => {
  render(<ExecList auto={false} onSelect={() => {}} />)
  // o mesmo dado aparece nos dois layouts (um escondido por CSS) → >= 1 ocorrência.
  expect((await screen.findAllByText('impl')).length).toBeGreaterThan(0)
  expect(screen.getAllByText('running').length).toBeGreaterThan(0)
  // 1ª carga pagina com limit/offset
  expect(urls.some((u) => u.includes('/executions?') && u.includes('limit=100'))).toBe(true)
})

test('buscar por nº da issue refaz a chamada com ?issue=', async () => {
  render(<ExecList auto={false} onSelect={() => {}} />)
  await screen.findAllByText('impl')
  fireEvent.change(screen.getByLabelText(/buscar execuções por número/), { target: { value: '468' } })
  await waitFor(() => expect(urls.some((u) => u.includes('q=468'))).toBe(true))
})

test('carregar mais busca uma janela MAIOR a partir do offset 0 (auto-refresh não encolhe)', async () => {
  // servidor com 150 runs: a 1ª página (limit=100) vem cheia → aparece "Carregar mais"
  const many = Array.from({ length: 150 }, (_, i) => ({ ...run, id: i + 1, issue_id: String(i) }))
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = new URL(String(url), 'http://x')
      const limit = Number(u.searchParams.get('limit') ?? '100')
      urls.push(String(url))
      return new Response(JSON.stringify({ executions: many.slice(0, limit) }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  render(<ExecList auto={false} onSelect={() => {}} />)
  const more = await screen.findByText(/Carregar mais/)
  fireEvent.click(more)
  // o fix: "carregar mais" busca limit=200 a partir do offset 0 (janela maior), não offset=100.
  // timeout folgado: a suíte cheia roda em paralelo e pode atrasar o refetch (evita flake de timing).
  await waitFor(
    () => expect(urls.some((u) => u.includes('limit=200') && u.includes('offset=0'))).toBe(true),
    { timeout: 3000 },
  )
})
