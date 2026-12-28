/**
 * UpdateControl (#501, ADR-0002): proposta de atualização na aba Comportamento.
 * Guarda contra regressão: mostra versão/proposta, aprova via POST /update/approve (clique humano),
 * e edita canal/token via PUT /update. Nada sobe sem o clique.
 */
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { UpdateControl } from './UpdateControl'
import type { UpdateState } from '@/lib/api'

const comProposta: UpdateState = {
  current_version: '0.1.0',
  channel: 'stable',
  pull_token_set: false,
  proposal: {
    version: '0.2.0',
    current_version: '0.1.0',
    channel: 'stable',
    image_digest: 'sha256:x',
    previous: '0.1.0',
    min_compatible: '0.1.0',
    breaking: false,
    rollback_safe: true,
    migrations: ['0011_x.sql'],
    html_url: 'https://x/0.2.0',
    at: '2026-12-28',
  },
  approved: null,
}
const semProposta: UpdateState = { ...comProposta, proposal: null }

function stub(estado: UpdateState) {
  const approve = vi.fn()
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/update/approve')) {
        approve(JSON.parse(String(init?.body)))
        body = { approved: { version: '0.2.0', image_digest: 'sha256:x', at: 'now' } }
      } else if (url.endsWith('/update') && method === 'GET') {
        body = estado
      } else if (url.endsWith('/update') && method === 'PUT') {
        put(JSON.parse(String(init?.body)))
        body = { channel: 'beta', pull_token_set: estado.pull_token_set }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { approve, put }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('mostra a versão atual e a proposta detectada', async () => {
  stub(comProposta)
  render(<UpdateControl />)
  await waitFor(() =>
    expect(screen.getByTestId('update-current').textContent).toContain('0.1.0'),
  )
  expect(screen.getByTestId('update-proposal').textContent).toContain('v0.2.0')
})

test('botão Atualizar envia POST /update/approve com a versão', async () => {
  const { approve } = stub(comProposta)
  render(<UpdateControl />)
  const btn = await screen.findByText('Atualizar para v0.2.0')
  fireEvent.click(btn)
  await waitFor(() => expect(approve).toHaveBeenCalledWith({ version: '0.2.0' }))
})

test('trocar o canal envia PUT /update', async () => {
  const { put } = stub(comProposta)
  render(<UpdateControl />)
  const sel = await screen.findByLabelText('Canal de release')
  fireEvent.change(sel, { target: { value: 'beta' } })
  await waitFor(() => expect(put).toHaveBeenCalledWith({ channel: 'beta' }))
})

test('sem proposta mostra "nenhuma atualização pendente"', async () => {
  stub(semProposta)
  render(<UpdateControl />)
  await waitFor(() => expect(screen.getByTestId('update-none')).toBeTruthy())
})
