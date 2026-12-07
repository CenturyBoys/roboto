import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { _resetConversationsCache, useConversations } from './use-conversations'

// stale-while-revalidate (#389): ao montar, o estado inicial JÁ vem do snapshot persistido
// (localStorage) — não `null` — e a revalidação (fetch) atualiza por baixo. Skeleton só sem cache.

const PERSISTED = [
  {
    issueId: '231', title: 'do cache', isEpic: false, latestRunId: 70, phaseAgent: 'impl',
    phaseState: 'running', attempts: 1, phaseCount: 1, tokens: 0, costUsd: 0, live: false,
    needsYou: false, updatedAt: '2026-12-01T10:00:00+00:00',
  },
]
const FRESH_EXECS = {
  executions: [
    { id: 71, issue_id: '232', agent: 'refine', state: 'waiting', attempt: 1, repo: 'o/r',
      created_at: '2026-12-02T09:00:00+00:00', updated_at: '2026-12-02T09:30:00+00:00' },
  ],
}

beforeEach(() => {
  localStorage.clear()
  _resetConversationsCache() // zera o cache de módulo (singleton) entre casos
  localStorage.setItem('rtok', 't')
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = String(url)
      const body = u.includes('/executions')
        ? FRESH_EXECS
        : u.endsWith('/issues/tree')
          ? { nodes: [{ number: 232, title: 'revalidado' }], edges: [] }
          : u.endsWith('/interactions')
            ? { interactions: [] }
            : u.endsWith('/costs')
              ? { by_execution: [] }
              : {}
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }),
  )
})
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

test('hidrata do localStorage no 1º mount (não começa em null)', () => {
  localStorage.setItem('frota.convs.v1', JSON.stringify(PERSISTED))
  const { result } = renderHook(() => useConversations(false))
  // 1º paint: já tem o snapshot do cache (SWR), antes de qualquer fetch terminar
  expect(result.current.convs).not.toBeNull()
  expect(result.current.convs?.[0]?.issueId).toBe('231')
})

test('revalida por baixo e atualiza pro dado novo (+ persiste)', async () => {
  localStorage.setItem('frota.convs.v1', JSON.stringify(PERSISTED))
  const { result } = renderHook(() => useConversations(false))
  await waitFor(() => expect(result.current.convs?.[0]?.issueId).toBe('232')) // veio do fetch
  // persistiu o snapshot novo p/ o próximo mount/reload
  const saved = JSON.parse(localStorage.getItem('frota.convs.v1') ?? '[]')
  expect(saved[0]?.issueId).toBe('232')
})

test('sem cache: começa null (skeleton) e popula após revalidar', async () => {
  const { result } = renderHook(() => useConversations(false))
  expect(result.current.convs).toBeNull() // 1º uso real → skeleton no componente
  await waitFor(() => expect(result.current.convs?.[0]?.issueId).toBe('232'))
})
