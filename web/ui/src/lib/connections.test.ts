import { beforeEach, expect, test } from 'vitest'
import {
  addConnection,
  getActiveConnection,
  listConnections,
  removeConnection,
  setActiveConnection,
  setActiveToken,
  updateConnection,
} from './connections'

beforeEach(() => localStorage.clear())

test('semeia a conexão "local" na primeira vez (lista vazia)', () => {
  const conns = listConnections()
  expect(conns).toHaveLength(1)
  expect(conns[0]).toMatchObject({ id: 'local', url: '', token: '' })
  expect(getActiveConnection().id).toBe('local')
})

test('migra o token legado (rtok) para a conexão local', () => {
  localStorage.setItem('rtok', 'tok-antigo')
  expect(getActiveConnection().token).toBe('tok-antigo')
})

test('conectar adiciona e já ativa o novo agente', () => {
  const c = addConnection({ label: 'arena', url: 'https://arena.nextia.app.br', token: 'abc' })
  expect(listConnections()).toHaveLength(2) // local + arena
  expect(getActiveConnection().id).toBe(c.id)
  expect(getActiveConnection().label).toBe('arena')
})

test('normaliza: apara espaços, tira barra final da URL, rótulo vazio vira "sem nome"', () => {
  const c = addConnection({ label: '  ', url: 'https://x.dev/ ', token: '  t  ' })
  expect(c.label).toBe('sem nome')
  expect(c.url).toBe('https://x.dev')
  expect(c.token).toBe('t')
})

test('trocar a conexão ativa', () => {
  const a = addConnection({ label: 'a', url: 'https://a', token: '1' })
  addConnection({ label: 'b', url: 'https://b', token: '2' })
  setActiveConnection(a.id)
  expect(getActiveConnection().label).toBe('a')
})

test('setActiveToken altera só a conexão ativa', () => {
  const a = addConnection({ label: 'a', url: 'https://a', token: '1' })
  setActiveToken('novo')
  expect(getActiveConnection().token).toBe('novo')
  expect(listConnections().find((c) => c.id === a.id)?.token).toBe('novo')
})

test('remover a ativa cai para a primeira restante', () => {
  const a = addConnection({ label: 'a', url: 'https://a', token: '1' })
  removeConnection(a.id) // a era a ativa (addConnection ativa)
  expect(listConnections().some((c) => c.id === a.id)).toBe(false)
  expect(getActiveConnection().id).toBe('local')
})

test('updateConnection edita rótulo/url/token da conexão certa', () => {
  const a = addConnection({ label: 'a', url: 'https://a', token: '1' })
  updateConnection(a.id, { label: 'arena prod', url: 'https://arena/' })
  const got = listConnections().find((c) => c.id === a.id)
  expect(got).toMatchObject({ label: 'arena prod', url: 'https://arena', token: '1' })
})
