import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { Timeline, parseAction } from './Timeline'
import type { Interaction } from '@/types'

let calls: string[] = []

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      calls.push(String(url))
      if (String(url).includes('/answer')) {
        return new Response(JSON.stringify({ id: 7, accepted: true, status: 'answered' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response(null, { status: 200 }) // SSE /events sem corpo no teste
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

const approval: Interaction = {
  id: 7,
  execution_id: 2,
  kind: 'approval',
  prompt: 'Bash\n{"command":"git push origin main"}',
  options: ['allow', 'deny'],
  status: 'pending',
  answer: null,
  answered_by: null,
}

test('parseAction separa a tool dos args (json formatado)', () => {
  const { tool, args } = parseAction('Bash\n{"command":"git push"}')
  expect(tool).toBe('Bash')
  expect(args).toContain('git push')
})

test('mostra o cartão de aprovação inline com tool, args e botões', async () => {
  render(<Timeline id={2} interactions={[approval]} live onChange={() => {}} />)
  expect(await screen.findByText('Bash')).toBeInTheDocument()
  expect(screen.getAllByText(/git push origin main/).length).toBeGreaterThanOrEqual(1)
  expect(screen.getByRole('button', { name: '✓ aprovar' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '✕ recusar' })).toBeInTheDocument()
})

test('aprovar resolve a interação (POST /interactions/:id/answer)', async () => {
  render(<Timeline id={2} interactions={[approval]} live onChange={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '✓ aprovar' }))
  await vi.waitFor(() => expect(calls.some((u) => u.includes('/interactions/7/answer'))).toBe(true))
})

test('tem caixa de steer e botão de interromper quando ao vivo', () => {
  render(<Timeline id={2} interactions={[]} live onChange={() => {}} />)
  expect(screen.getByTestId('timeline-steer')).toBeInTheDocument()
  expect(screen.getByTestId('timeline-interrupt')).toBeInTheDocument()
})

test('sessão parada: sem botão de interromper', () => {
  render(<Timeline id={2} interactions={[]} live={false} onChange={() => {}} />)
  expect(screen.queryByTestId('timeline-interrupt')).not.toBeInTheDocument()
})

test('Fatia 3: empty-state da thread (sem eventos) em vez de área branca', () => {
  render(<Timeline id={2} interactions={[]} live={false} onChange={() => {}} />)
  expect(screen.getByTestId('thread-empty')).toHaveTextContent('Conversa iniciando')
})

test('Fatia 3: Enter envia; Shift+Enter NÃO envia (quebra linha)', async () => {
  render(<Timeline id={2} interactions={[]} live onChange={() => {}} />)
  const box = screen.getByTestId('timeline-steer')
  fireEvent.change(box, { target: { value: 'orienta isso' } })
  // Shift+Enter: não dispara envio
  fireEvent.keyDown(box, { key: 'Enter', shiftKey: true })
  // Enter puro: envia (POST /executions/:id/message)
  fireEvent.keyDown(box, { key: 'Enter' })
  await vi.waitFor(() => expect(calls.some((u) => u.includes('/message'))).toBe(true))
  // exatamente 1 chamada (o Shift+Enter não contou)
  expect(calls.filter((u) => u.includes('/message')).length).toBe(1)
})

test('enviar mensagem RECARREGA o feed (onChange) — a msg enviada aparece', async () => {
  // bug: a msg enviada não aparecia porque o front não recarregava o feed depois do POST /message.
  const onChange = vi.fn()
  render(<Timeline id={2} interactions={[]} live onChange={onChange} />)
  const box = screen.getByTestId('timeline-steer')
  fireEvent.change(box, { target: { value: 'oi agente' } })
  fireEvent.keyDown(box, { key: 'Enter' })
  await vi.waitFor(() => expect(calls.some((u) => u.includes('/message'))).toBe(true))
  await vi.waitFor(() => expect(onChange).toHaveBeenCalled()) // recarrega → mensagem aparece
})

test('fase EM VOO sem evento ainda vira card-placeholder (não "some")', () => {
  // bug: impl recém-claimed rodando CI em silêncio não tinha evento → sem card (parecia sumir). Agora
  // a fase não-terminal sem evento ganha um card com "motor iniciando…".
  const refineEv = {
    id: 1, kind: 'message' as const, text: '✅ DoR aplicado', tool: '', at: '2026-12-11T00:00:00Z',
    execution_id: 383,
  }
  render(
    <Timeline
      id={109}
      interactions={[]}
      live
      onChange={() => {}}
      issueEvents={[refineEv]}
      phases={{
        '383': { agent: 'refine', state: 'done', tokens: 0, cost_usd: 0 },
        '384': { agent: 'impl', state: 'running', tokens: 0, cost_usd: 0 }, // em voo, sem evento
      }}
    />,
  )
  expect(screen.getByText('✅ DoR aplicado')).toBeInTheDocument() // fase refino (com evento)
  expect(screen.getByText(/motor iniciando/)).toBeInTheDocument() // fase impl (placeholder)
  expect(screen.getByText('Implementação')).toBeInTheDocument() // label veio do objeto phases
})

test('evento author=alert aparece no thread como ALERTA (chama atenção)', async () => {
  // #386: a escalada do auto-merge vira um session_event author="alert" → render em destaque.
  const body = 'data: ' + JSON.stringify({
    id: 1, kind: 'message', author: 'alert',
    text: '⚠️ auto-merge do PR #532 falhou 5x — precisa de merge manual.',
  }) + '\n\n'
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      String(url).includes('/events')
        ? new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } })
        : new Response(null, { status: 200 }),
    ),
  )
  render(<Timeline id={2} interactions={[]} live={false} onChange={() => {}} />)
  // o rótulo de atenção e o texto do alerta aparecem
  expect(await screen.findByText('⚠️ atenção')).toBeInTheDocument()
  expect(screen.getByText(/falhou 5x/)).toBeInTheDocument()
})
