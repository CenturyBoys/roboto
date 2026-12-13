import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { IssueProviderControl } from './IssueProviderControl'

function stub(running = 'github') {
  const put = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/issue-provider') && method === 'GET') {
        body = {
          running,
          saved: running,
          options: ['github', 'native', 'jira', 'monday', 'trello'],
          pending_restart: false,
        }
      } else if (url.endsWith('/issue-provider') && method === 'PUT') {
        const value = JSON.parse(String(init?.body)).value as string
        put({ value })
        body = {
          running,
          saved: value,
          options: ['github', 'native', 'jira', 'monday', 'trello'],
          pending_restart: value !== running,
        }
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

test('mostra as 5 origens e troca a selecionável', async () => {
  const put = stub('github')
  render(<IssueProviderControl />)
  // as 5 origens aparecem (ativas + roadmap)
  expect(await screen.findByText('GitHub')).toBeInTheDocument()
  expect(screen.getByText('Nativa')).toBeInTheDocument()
  expect(screen.getByText('Jira')).toBeInTheDocument()
  expect(screen.getByText('Monday')).toBeInTheDocument()
  expect(screen.getByText('Trello')).toBeInTheDocument()
  // clica em "Nativa" → PUT /issue-provider com o valor
  fireEvent.click(screen.getByText('Nativa'))
  await waitFor(() => expect(put).toHaveBeenCalledWith({ value: 'native' }))
})

test('SaaS ficam desabilitados e não disparam troca', async () => {
  const put = stub('github')
  render(<IssueProviderControl />)
  const jira = (await screen.findByText('Jira')).closest('button')!
  expect(jira).toBeDisabled()
  expect(jira).not.toHaveAttribute('aria-pressed')
  fireEvent.click(jira)
  // click num disabled não chama a API
  expect(put).not.toHaveBeenCalled()
})
