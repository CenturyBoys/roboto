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

test('clicar num PR da lista dispara a revisão dele', async () => {
  renderIt()
  fireEvent.click(await screen.findByTestId('open-pr-199'))
  await vi.waitFor(() =>
    expect(calls.some((u) => u.includes('/prs/199/review'))).toBe(true),
  )
})
