import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SecretGate } from './SecretGate'

let posted: string[] = []

beforeEach(() => {
  posted = []
  localStorage.setItem('rtok', 't')
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST') posted.push(String(url))
      return new Response(JSON.stringify({ id: 7, state: 'queued' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

test('mostra os caminhos barrados e NÃO libera sem confirmação', async () => {
  render(<SecretGate id={7} paths={['src/a.ts', 'public/b.js']} onLiberated={() => {}} />)
  expect(screen.getByTestId('exec-secret-paths')).toHaveTextContent('src/a.ts')
  expect(screen.getByTestId('exec-secret-paths')).toHaveTextContent('public/b.js')
  fireEvent.click(screen.getByTestId('exec-allow-secret')) // abre o diálogo, não posta ainda
  expect(posted).toEqual([])
})

test('confirmar posta /allow-secret e chama onLiberated (recarrega o feed)', async () => {
  const onLiberated = vi.fn()
  render(<SecretGate id={7} paths={['src/a.ts']} onLiberated={onLiberated} />)
  fireEvent.click(screen.getByTestId('exec-allow-secret'))
  fireEvent.click(await screen.findByText('Liberar push'))
  await waitFor(() => expect(posted.some((u) => u.endsWith('/executions/7/allow-secret'))).toBe(true))
  await waitFor(() => expect(onLiberated).toHaveBeenCalled())
})
