import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { ReviewPr } from './ReviewPr'
import { ToastProvider } from './ui/toast'

let calls: string[] = []

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      calls.push(String(url))
      if (String(url).endsWith('/prs')) {
        return json({
          repo: 'arenavalendo/main',
          prs: [{ number: 199, title: 'Implementar quórum', author: 'dev1' }],
        })
      }
      if (String(url).includes('/review')) {
        return json({ approved: true, issues: [], number: 199, author: 'dev1' })
      }
      return json({})
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

function renderIt() {
  render(
    <ToastProvider>
      <ReviewPr />
    </ToastProvider>,
  )
}

test('lista os PRs abertos (número, título, autor)', async () => {
  renderIt()
  expect(await screen.findByText('Implementar quórum')).toBeInTheDocument()
  expect(screen.getByText('#199')).toBeInTheDocument()
  expect(screen.getByText('dev1')).toBeInTheDocument()
})

test('clicar num PR revisa SÓ após confirmar', async () => {
  vi.stubGlobal('confirm', vi.fn(() => true))
  renderIt()
  fireEvent.click(await screen.findByTestId('open-pr-199'))
  await vi.waitFor(() =>
    expect(calls.some((u) => u.includes('/prs/199/review'))).toBe(true),
  )
})

test('cancelar a confirmação NÃO revisa', async () => {
  vi.stubGlobal('confirm', vi.fn(() => false))
  renderIt()
  fireEvent.click(await screen.findByTestId('open-pr-199'))
  await new Promise((r) => setTimeout(r, 50))
  expect(calls.some((u) => u.includes('/review'))).toBe(false)
})

test('aprovado COM menores: oferece polir e dispara o correct', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      calls.push(String(url))
      if (String(url).endsWith('/prs')) return json({ repo: 'r', prs: [] })
      if (String(url).includes('/review')) {
        return json({ approved: true, issues: ['[menor] nomear a constante'], author: 'dev1' })
      }
      return json({ run_id: 42 }) // /correct
    }),
  )
  renderIt()
  // digita e revisa
  fireEvent.change(screen.getByPlaceholderText(/nº do PR/), { target: { value: '7' } })
  fireEvent.click(screen.getByRole('button', { name: 'revisar PR' }))
  const polir = await screen.findByRole('button', { name: /Polir os menores/ })
  fireEvent.click(polir)
  await vi.waitFor(() => expect(calls.some((u) => u.includes('/prs/7/correct'))).toBe(true))
})
