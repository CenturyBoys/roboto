import { expect, test } from 'vitest'
import { collapseEvents } from './collapse'
import type { FeedEvent } from '@/types'

const ev = (p: Partial<FeedEvent> & Pick<FeedEvent, 'id' | 'kind'>): FeedEvent => ({
  text: '',
  tool: '',
  at: '2026-12-04T00:00:00Z',
  ...p,
})

test('preserva o autor da mensagem (resumido): sistema no fim do burst', () => {
  const items = collapseEvents([
    ev({ id: 1, kind: 'tool_call', tool: 'Bash' }),
    ev({ id: 2, kind: 'message', text: '🔒 bloqueado', author: 'system' }),
  ])
  const msg = items.find((i) => i.type === 'msg')
  expect(msg).toMatchObject({ type: 'msg', text: '🔒 bloqueado', author: 'system' })
})

test('preserva o autor no modo detalhado e marca o steer humano', () => {
  const items = collapseEvents(
    [
      ev({ id: 1, kind: 'user', text: 'use pnpm', author: 'human' }),
      ev({ id: 2, kind: 'message', text: 'ok', author: 'worker' }),
    ],
    false,
  )
  expect(items[0]).toMatchObject({ kind: 'user', author: 'human' })
  expect(items[1]).toMatchObject({ kind: 'message', author: 'worker' })
})
