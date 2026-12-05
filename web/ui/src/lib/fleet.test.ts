import { expect, test } from 'vitest'
import { groupConversations, convBucket } from './fleet'
import type { Execution, IssueGraph } from '@/types'

const run = (p: Partial<Execution> & Pick<Execution, 'id' | 'issue_id' | 'agent' | 'state'>): Execution => ({
  tenant: 'acme',
  repo: 'a/b',
  attempt: 0,
  created_at: `2026-12-04T00:00:${String(p.id).padStart(2, '0')}Z`,
  updated_at: `2026-12-04T01:00:${String(p.id).padStart(2, '0')}Z`,
  ...p,
})

test('agrupa runs por issue; status = fase ATUAL (run mais recente)', () => {
  // issue 469: refino(done) → impl(failed) → impl(failed) = 2 tentativas de impl
  const runs = [
    run({ id: 1, issue_id: '469', agent: 'refine', state: 'done' }),
    run({ id: 2, issue_id: '469', agent: 'impl', state: 'failed' }),
    run({ id: 3, issue_id: '469', agent: 'impl', state: 'failed' }),
  ]
  const convs = groupConversations(runs, null, {}, new Set())
  expect(convs).toHaveLength(1)
  const c = convs[0]
  expect(c.issueId).toBe('469')
  expect(c.phaseAgent).toBe('impl') // fase atual = o run mais recente, não o refino
  expect(c.phaseState).toBe('failed')
  expect(c.attempts).toBe(2) // 2 runs de impl
  expect(c.phaseCount).toBe(3) // 3 runs no total
  expect(c.latestRunId).toBe(3)
  expect(convBucket(c)).toBe('falhas') // bucket pela fase atual (não "algum run já falhou")
})

test('soma custo por issue e marca live/needsYou', () => {
  const runs = [
    run({ id: 10, issue_id: '500', agent: 'impl', state: 'running', live: true }),
    run({ id: 11, issue_id: '500', agent: 'refine', state: 'done' }),
  ]
  const cost = { 10: { tokens: 100, cost_usd: 0.05 }, 11: { tokens: 50, cost_usd: 0.02 } }
  const convs = groupConversations(runs, null, cost, new Set([10]))
  const c = convs[0]
  expect(c.tokens).toBe(150)
  expect(c.costUsd).toBeCloseTo(0.07)
  expect(c.live).toBe(true)
  expect(c.needsYou).toBe(true)
})

test('épico com filhos vira card de épico (barra de filhos)', () => {
  const tree: IssueGraph = {
    repo: 'a/b',
    nodes: [
      { number: 470, title: 'Épico X', labels: [], is_epic: true, state: 'open' },
      { number: 471, title: 'filho A', labels: [], is_epic: false, state: 'closed' },
      { number: 472, title: 'filho B', labels: [], is_epic: false, state: 'open' },
    ],
    edges: [
      { from: 470, to: 471, kind: 'epic-child' },
      { from: 470, to: 472, kind: 'epic-child' },
    ],
    has_cycle: false,
  }
  // épico 470 SEM run próprio → ainda entra, abrindo a épico-thread (latestRunId=0)
  const convs = groupConversations([], tree, {}, new Set())
  const epic = convs.find((c) => c.issueId === '470')!
  expect(epic.isEpic).toBe(true)
  expect(epic.childrenTotal).toBe(2)
  expect(epic.childrenClosed).toBe(1)
  expect(epic.latestRunId).toBe(0)
})

test('ordena: precisa-de-você/ao-vivo primeiro, depois por última atividade', () => {
  const runs = [
    run({ id: 20, issue_id: '600', agent: 'impl', state: 'done', updated_at: '2026-12-04T05:00:00Z' }),
    run({ id: 21, issue_id: '601', agent: 'impl', state: 'running', live: true, updated_at: '2026-12-04T02:00:00Z' }),
  ]
  const convs = groupConversations(runs, null, {}, new Set())
  expect(convs[0].issueId).toBe('601') // live sobe mesmo sendo mais antigo
})
