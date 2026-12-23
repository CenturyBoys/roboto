/**
 * HygieneControl (#472): limiares do agente de higiene na aba Comportamento.
 * Guarda contra regressão: os campos EXISTEM, lêem o estado do backend e salvam via PUT /hygiene.
 */
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { HygieneControl } from './HygieneControl'
import type { HygieneConfig } from '@/lib/api'

const defaults: HygieneConfig = {
  disk_gc_pct: 85,
  build_cache_cap_gb: 20,
  worktree_max_age_days: 7,
  hygiene_interval_s: 1800,
}

function stub(current: HygieneConfig = defaults) {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/hygiene') && method === 'GET') {
        body = current
      } else if (url.endsWith('/hygiene') && method === 'PUT') {
        const patch = JSON.parse(String(init?.body)) as Partial<HygieneConfig>
        put(patch)
        body = { ...current, ...patch }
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

test('renderiza os quatro campos com os valores atuais', async () => {
  stub()
  render(<HygieneControl />)
  // aguarda o GET /hygiene popular os campos
  await waitFor(() => {
    expect(
      (screen.getByLabelText('Limiar de disco para GC (%)') as HTMLInputElement).value,
    ).toBe('85')
  })
  expect(
    (screen.getByLabelText('Teto do build cache do Docker (GB)') as HTMLInputElement).value,
  ).toBe('20')
  expect(
    (screen.getByLabelText('Idade máxima de worktree/clone (dias)') as HTMLInputElement).value,
  ).toBe('7')
  expect(
    (screen.getByLabelText('Intervalo do tick de higiene (s)') as HTMLInputElement).value,
  ).toBe('1800')
})

test('salvar disk_gc_pct envia PUT /hygiene com o campo correto', async () => {
  const put = stub()
  render(<HygieneControl />)
  const input = await screen.findByLabelText('Limiar de disco para GC (%)')
  // altera o campo e clica em Salvar
  fireEvent.change(input, { target: { value: '90' } })
  // pega o botão Salvar do bloco deste campo (o 1º Salvar visível)
  const botoes = screen.getAllByText('Salvar')
  fireEvent.click(botoes[0])
  await waitFor(() => expect(put).toHaveBeenCalledWith({ disk_gc_pct: 90 }))
})

test('salvar hygiene_interval_s envia PUT /hygiene com o intervalo correto', async () => {
  const put = stub()
  render(<HygieneControl />)
  const input = await screen.findByLabelText('Intervalo do tick de higiene (s)')
  fireEvent.change(input, { target: { value: '3600' } })
  // o botão Salvar deste campo é o 4º (ordem: gc_pct, cache, worktree, intervalo)
  const botoes = screen.getAllByText('Salvar')
  fireEvent.click(botoes[3])
  await waitFor(() => expect(put).toHaveBeenCalledWith({ hygiene_interval_s: 3600 }))
})
