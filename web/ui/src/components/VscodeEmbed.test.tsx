import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { VscodeEmbed } from './VscodeEmbed'
import { ToastProvider } from './ui/toast'

const URL = 'http://localhost:8089'

// stub de fetch: GET /vscode devolve o status (running inicial); POST /vscode/start liga.
function stub(running = false) {
  const start = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = { running, url: URL }
      if (url.endsWith('/vscode/start') && method === 'POST') {
        start()
        body = { running: true, url: URL }
      } else if (url.endsWith('/vscode') && method === 'GET') {
        body = { running, url: URL }
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return { start }
}

// o toast é usado pelo componente — envolve com o provider nos testes.
function renderEmbed(onClose = vi.fn()) {
  return render(
    <ToastProvider>
      <VscodeEmbed onClose={onClose} />
    </ToastProvider>,
  )
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('ligado: renderiza o iframe do VS Code apontando para a url', async () => {
  stub(true)
  renderEmbed()
  const frame = (await screen.findByTitle('VS Code web')) as HTMLIFrameElement
  expect(frame.tagName).toBe('IFRAME')
  expect(frame.getAttribute('src')).toBe(URL)
})

test('"Abrir em nova aba" chama window.open com a url', async () => {
  stub(true)
  const open = vi.fn()
  vi.stubGlobal('open', open)
  renderEmbed()
  fireEvent.click(await screen.findByRole('button', { name: 'abrir em nova aba' }))
  expect(open).toHaveBeenCalledWith(URL, '_blank')
})

test('X chama onClose (volta pra onde o usuário estava)', async () => {
  stub(true)
  const onClose = vi.fn()
  renderEmbed(onClose)
  // garante que montou (iframe presente) antes de fechar
  await screen.findByTitle('VS Code web')
  fireEvent.click(screen.getByRole('button', { name: 'fechar' }))
  expect(onClose).toHaveBeenCalledTimes(1)
})

test('desligado: mostra o prompt de ligar (sem iframe)', async () => {
  stub(false)
  renderEmbed()
  expect(await screen.findByText('VS Code desligado')).toBeInTheDocument()
  expect(screen.queryByTitle('VS Code web')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Ligar VS Code' })).toBeInTheDocument()
})

test('desligado: "Ligar VS Code" chama POST /vscode/start e aí monta o iframe', async () => {
  const { start } = stub(false)
  renderEmbed()
  fireEvent.click(await screen.findByRole('button', { name: 'Ligar VS Code' }))
  await waitFor(() => expect(start).toHaveBeenCalledTimes(1))
  const frame = (await screen.findByTitle('VS Code web')) as HTMLIFrameElement
  expect(frame.getAttribute('src')).toBe(URL)
})
