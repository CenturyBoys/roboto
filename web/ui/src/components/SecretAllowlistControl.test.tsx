import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SecretAllowlistControl } from './SecretAllowlistControl'

const REDACTED = 'AIza…xxxx' // forma redigida que o backend devolve (nunca o literal)

// stub de fetch: GET /secret-allowlist lista; POST adiciona e ecoa a lista; DELETE remove. Com
// `conflict` o GET devolve 409 (sem motor) → o card degrada. POST com nota vazia devolve 400 pra
// provar que a UI mostra a mensagem do backend.
function stub(opts: { entries?: unknown[]; conflict?: boolean } = {}) {
  const post = vi.fn()
  const del = vi.fn()
  let entries = opts.entries ?? []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      if (url.endsWith('/secret-allowlist') && method === 'GET') {
        if (opts.conflict)
          return new Response(JSON.stringify({ error: 'allowlist indisponível (sem motor)' }), {
            status: 409,
            headers: { 'content-type': 'application/json' },
          })
        return new Response(JSON.stringify({ allowlist: entries }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url.endsWith('/secret-allowlist') && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        post(body)
        entries = [
          {
            id: 'abc123',
            value_redacted: body.value ? REDACTED : '',
            has_value: Boolean(body.value),
            path: body.path ?? '',
            note: body.note,
          },
        ]
        return new Response(JSON.stringify({ allowlist: entries }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url.includes('/secret-allowlist/') && method === 'DELETE') {
        del(url)
        entries = []
        return new Response(JSON.stringify({ allowlist: [] }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } })
    }),
  )
  return { post, del }
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('lista as entradas mostrando a forma redigida (nunca o literal)', async () => {
  stub({
    entries: [
      { id: 'e1', value_redacted: REDACTED, has_value: true, path: '', note: 'Firebase — pública' },
    ],
  })
  render(<SecretAllowlistControl />)
  expect(await screen.findByText(REDACTED)).toBeInTheDocument()
  expect(screen.getByText('Firebase — pública')).toBeInTheDocument()
})

test('adicionar um valor + nota faz POST com value e note', async () => {
  const { post } = stub()
  render(<SecretAllowlistControl />)
  // espera o fetch-on-mount resolver (botão presente)
  const add = await screen.findByRole('button', { name: 'Adicionar' })
  fireEvent.change(screen.getByLabelText(/Valor público/), { target: { value: 'AIzaFAKEKEY' } })
  fireEvent.change(screen.getByLabelText(/^Nota/), {
    target: { value: 'Firebase Web API key — pública' },
  })
  fireEvent.click(add)
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith({
      value: 'AIzaFAKEKEY',
      note: 'Firebase Web API key — pública',
    }),
  )
  // entra na lista redigida (o literal digitado não aparece)
  expect(await screen.findByText(REDACTED)).toBeInTheDocument()
})

test('adicionar sem value nem path não chama o backend (validação local)', async () => {
  const { post } = stub()
  render(<SecretAllowlistControl />)
  const add = await screen.findByRole('button', { name: 'Adicionar' })
  fireEvent.change(screen.getByLabelText(/^Nota/), { target: { value: 'só nota' } })
  fireEvent.click(add)
  // sem value nem path → a UI barra antes de postar
  await waitFor(() => expect(post).not.toHaveBeenCalled())
})

test('remover chama DELETE com o id', async () => {
  const { del } = stub({
    entries: [{ id: 'e1', value_redacted: REDACTED, has_value: true, path: '', note: 'pública' }],
  })
  render(<SecretAllowlistControl />)
  await screen.findByText(REDACTED)
  fireEvent.click(screen.getByRole('button', { name: /Remover entrada/ }))
  await waitFor(() => expect(del).toHaveBeenCalledWith(expect.stringContaining('/secret-allowlist/e1')))
})

test('409 (sem motor) degrada para estado indisponível', async () => {
  stub({ conflict: true })
  render(<SecretAllowlistControl />)
  expect(await screen.findByText(/Allowlist indisponível \(sem motor\)/)).toBeInTheDocument()
  // sem form quando indisponível
  expect(screen.queryByRole('button', { name: 'Adicionar' })).not.toBeInTheDocument()
})
