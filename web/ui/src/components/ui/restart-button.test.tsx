import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { RestartButton } from './restart-button'
import { ToastProvider } from './toast'

// Stub do fetch: POST /restart → {restarting:true}; GET /healthz → ok. Registra as chamadas de
// /restart p/ a asserção. jsdom não implementa location.reload → substituímos por um spy.
function stub() {
  const restartCalls: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/restart') && method === 'POST') {
        restartCalls.push(url)
        body = { restarting: true }
      } else if (url.endsWith('/healthz')) {
        body = { ok: true, mode: 'running', engine: 'claude_code', autonomy: 'free' }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return restartCalls
}

beforeEach(() => {
  localStorage.setItem('rtok', 't')
  // jsdom não implementa reload; redefinimos location c/ um spy p/ a sondagem poder "recarregar".
  Object.defineProperty(window, 'location', {
    value: { ...window.location, reload: vi.fn() },
    writable: true,
  })
})
afterEach(() => vi.unstubAllGlobals())

test('clica → POST /restart e sonda /healthz até recarregar', async () => {
  const restartCalls = stub()
  // tempos minúsculos p/ o teste ser determinístico (sem fake timers).
  render(
    <ToastProvider>
      <RestartButton pollMs={5} firstDelayMs={5} deadlineMs={2000} />
    </ToastProvider>,
  )
  fireEvent.click(screen.getByText('Reiniciar para aplicar'))
  // disparou o /restart…
  await waitFor(() => expect(restartCalls.length).toBe(1))
  // …e, com /healthz respondendo ok, acaba recarregando a página.
  await waitFor(() => expect(window.location.reload).toHaveBeenCalled())
})
