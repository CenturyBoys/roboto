import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { ConnectDialog } from './ConnectDialog'

function mockFetch(status: number, body: unknown = { ok: true, mode: 'running' }) {
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'content-type': 'application/json' },
        }),
    ),
  )
}

beforeEach(() => localStorage.clear())
afterEach(() => vi.unstubAllGlobals())

test('Conectar fica desabilitado sem token e habilita ao preencher', () => {
  render(<ConnectDialog onClose={vi.fn()} onConnected={vi.fn()} />)
  const btn = screen.getByTestId('connect-submit')
  expect(btn).toBeDisabled()
  fireEvent.change(screen.getByTestId('connect-token'), { target: { value: 'tok' } })
  expect(btn).toBeEnabled()
})

test('URL inválida mantém o botão desabilitado mesmo com token', () => {
  render(<ConnectDialog onClose={vi.fn()} onConnected={vi.fn()} />)
  fireEvent.change(screen.getByTestId('connect-token'), { target: { value: 'tok' } })
  fireEvent.change(screen.getByTestId('connect-url'), { target: { value: 'nao-e-url' } })
  expect(screen.getByTestId('connect-submit')).toBeDisabled()
})

test('conecta: testa a saúde, salva e fecha', async () => {
  mockFetch(200)
  const onConnected = vi.fn()
  const onClose = vi.fn()
  render(<ConnectDialog onClose={onClose} onConnected={onConnected} />)
  fireEvent.change(screen.getByTestId('connect-url'), { target: { value: 'https://arena.dev' } })
  fireEvent.change(screen.getByTestId('connect-token'), { target: { value: 'tok' } })
  fireEvent.click(screen.getByTestId('connect-submit'))
  await vi.waitFor(() => expect(onConnected).toHaveBeenCalledOnce())
  expect(onClose).toHaveBeenCalledOnce()
  expect(onConnected.mock.calls[0][0]).toMatchObject({ url: 'https://arena.dev', token: 'tok' })
})

test('token recusado (401): mostra erro e NÃO fecha', async () => {
  mockFetch(401, { error: 'no' })
  const onClose = vi.fn()
  render(<ConnectDialog onClose={onClose} onConnected={vi.fn()} />)
  fireEvent.change(screen.getByTestId('connect-token'), { target: { value: 'ruim' } })
  fireEvent.click(screen.getByTestId('connect-submit'))
  expect(await screen.findByText(/token recusado/)).toBeInTheDocument()
  expect(onClose).not.toHaveBeenCalled()
})
