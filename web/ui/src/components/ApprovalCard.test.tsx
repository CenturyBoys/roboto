import { expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { ApprovalCard } from './ApprovalCard'
import type { Interaction } from '@/types'

const base: Interaction = {
  id: 7,
  execution_id: 2,
  kind: 'approval',
  prompt: 'Bash\n{"command":"git push origin main"}',
  options: ['allow', 'deny'],
  status: 'pending',
  answer: null,
  answered_by: null,
}

function render1(over: Partial<Interaction> = {}, props: Record<string, unknown> = {}) {
  const onDecide = vi.fn()
  render(
    <ApprovalCard
      interaction={{ ...base, ...over }}
      busy={false}
      reason=""
      onReason={() => {}}
      onDecide={onDecide}
      {...props}
    />,
  )
  return onDecide
}

test('aprovação: mostra a tool, título humano, o call literal e os botões sim/não', () => {
  render1()
  expect(screen.getByText('Bash')).toBeInTheDocument() // tool cru no header
  expect(screen.getByText(/Rodar: git push origin main/)).toBeInTheDocument() // título humano
  expect(screen.getAllByText(/git push origin main/).length).toBeGreaterThanOrEqual(1) // título + bloco
  expect(screen.getByRole('button', { name: '✓ aprovar' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '✕ recusar' })).toBeInTheDocument()
})

test('título humano usa o basename do file_path (Editar <arquivo>)', () => {
  render1({ prompt: 'Edit\n{"file_path":"/work/arenavalendo/main/docs/devops/security.md"}' })
  expect(screen.getByText('Editar security.md')).toBeInTheDocument()
})

test('aprovar chama onDecide com a opção afirmativa', () => {
  const onDecide = render1()
  fireEvent.click(screen.getByRole('button', { name: '✓ aprovar' }))
  expect(onDecide).toHaveBeenCalledWith('allow')
})

test('risco alto: o "sim" NÃO é o botão amarelo (vira outline vermelho)', () => {
  render1({}, { risk: { level: 'alto', reasons: ['mexe em produção'] } })
  const sim = screen.getByRole('button', { name: '✓ aprovar' })
  expect(sim.className).toMatch(/text-destructive/)
  expect(sim.className).not.toMatch(/bg-accent/)
  expect(screen.getByText(/mexe em produção/)).toBeInTheDocument()
  expect(screen.getByText(/risco alto/)).toBeInTheDocument()
})

test('decisão de opções nomeadas: botões crus, sem call block', () => {
  const onDecide = render1({ kind: 'decision', prompt: 'Redis ou DB?', options: ['Redis', 'DB'] })
  expect(screen.getByText('Redis ou DB?')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Redis' }))
  expect(onDecide).toHaveBeenCalledWith('Redis')
})

test('resolvida: colapsa numa linha de auditoria', () => {
  render1({ status: 'answered', answer: 'allow', answered_by: 'ximit' })
  expect(screen.getByText(/✓ allow — ximit/)).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})
