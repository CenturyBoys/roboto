import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ToastProvider } from './ui/toast'
import { IssueStatusMapEditor } from './IssueStatusMapEditor'

function stub() {
  const put = vi.fn()
  const state = {
    providers: {
      jira: {
        map: { Backlog: 'backlog', 'Em teste': 'in-review' },
        default: { Backlog: 'backlog', 'To Do': 'to-do' },
        pending_restart: false,
      },
      monday: {
        map: { 'Working on it': 'in-progress' },
        default: { 'Working on it': 'in-progress' },
        pending_restart: false,
        columns: { status: '', labels: '', people: '', body: '' },
      },
    },
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      let body: unknown = {}
      if (url.endsWith('/issue-status-map') && method === 'GET') {
        body = state
      } else if (url.endsWith('/issue-status-map') && method === 'PUT') {
        const parsed = JSON.parse(String(init?.body)) as {
          provider: string
          map: Record<string, string>
        }
        put(parsed)
        body = state
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return put
}

function renderEditor() {
  return render(
    <ToastProvider>
      <IssueStatusMapEditor />
    </ToastProvider>,
  )
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

test('renderiza as linhas do mapa e o select canônico tem os 8 slugs', async () => {
  stub()
  renderEditor()
  // 2 linhas do jira + 1 do monday = 3 inputs de "status do board"
  await waitFor(() =>
    expect(screen.getAllByRole('textbox', { name: /status do board/ }).length).toBeGreaterThanOrEqual(3),
  )
  // o input com o nome nativo foi preenchido pelo map
  expect(screen.getByDisplayValue('Em teste')).toBeInTheDocument()
  // o select canônico lista os 8 status
  const selects = screen.getAllByRole('combobox', { name: /status canônico/ })
  expect(within(selects[0]).getAllByRole('option')).toHaveLength(8)
})

test('adicionar e remover linhas funciona', async () => {
  stub()
  renderEditor()
  await screen.findByDisplayValue('Em teste')
  const antes = screen.getAllByRole('textbox', { name: /status do board/ }).length
  fireEvent.click(screen.getAllByRole('button', { name: /status/ })[0]) // ＋ status do 1º SaaS
  await waitFor(() =>
    expect(screen.getAllByRole('textbox', { name: /status do board/ }).length).toBe(antes + 1),
  )
  // remove a 1ª linha (✕)
  fireEvent.click(screen.getAllByRole('button', { name: /remover/ })[0])
  await waitFor(() =>
    expect(screen.getAllByRole('textbox', { name: /status do board/ }).length).toBe(antes),
  )
})

test('nome nativo duplicado bloqueia o Aplicar', async () => {
  const put = stub()
  renderEditor()
  await screen.findByDisplayValue('Em teste')
  // duplica: muda "Em teste" p/ "Backlog" → dois "Backlog" no jira
  fireEvent.change(screen.getByDisplayValue('Em teste'), { target: { value: 'Backlog' } })
  const aplicar = await screen.findByRole('button', { name: /Aplicar/ })
  expect(aplicar).toBeDisabled()
  expect(put).not.toHaveBeenCalled()
})

test('aplicar válido faz PUT com {provider, map}', async () => {
  const put = stub()
  renderEditor()
  await screen.findByDisplayValue('Em teste')
  // edita uma linha do jira p/ sujar o rascunho e habilitar o Aplicar
  fireEvent.change(screen.getByDisplayValue('Em teste'), { target: { value: 'Em revisão' } })
  const aplicar = await screen.findByRole('button', { name: /Aplicar/ })
  fireEvent.click(aplicar)
  // confirm dialog → "Salvar mapeamento"
  const confirmar = await screen.findByRole('button', { name: /Salvar mapeamento/ })
  fireEvent.click(confirmar)
  await waitFor(() => expect(put).toHaveBeenCalled())
  const arg = put.mock.calls[0][0]
  expect(arg.provider).toBe('jira')
  expect(arg.map['Em revisão']).toBe('in-review')
  expect(arg.map.Backlog).toBe('backlog')
})
