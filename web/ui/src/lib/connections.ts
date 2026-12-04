// Registro de CONEXÕES (torre de controle): o PWA fala com VÁRIOS backends Potter, cada um = um
// "agente" (uma base URL + um token bearer). Antes a UI tinha um token só (`rtok`) contra o mesmo
// host; agora guarda uma LISTA e qual está ativa. O modelo é forward-compatible: hoje você cola o
// token; no próximo corte o login (URL+senha ou Google) apenas PREENCHE esse token — a forma da
// conexão não muda. É o único lugar que conhece o localStorage de conexão; `api.ts` e o SSE só
// perguntam a conexão ativa.

export type Connection = {
  id: string
  label: string
  url: string // base do backend; '' = mesmo host que serve o PWA (local, sem CORS)
  token: string // bearer (CONSOLE_TOKEN); emitido pelo login no futuro
}

const CONNS_KEY = 'rt_conns'
const ACTIVE_KEY = 'rt_active'
const LEGACY_TOKEN_KEY = 'rtok' // token único da versão antiga (migração)

function newId(): string {
  // ids opacos; crypto.randomUUID existe em todo browser moderno (fallback defensivo p/ teste).
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `c${Date.now()}${Math.floor(Math.random() * 1e6)}`
}

function read(): Connection[] {
  try {
    const raw = localStorage.getItem(CONNS_KEY)
    const arr = raw ? (JSON.parse(raw) as unknown) : []
    return Array.isArray(arr) ? (arr as Connection[]) : []
  } catch {
    return []
  }
}

function write(conns: Connection[]): void {
  localStorage.setItem(CONNS_KEY, JSON.stringify(conns))
}

// Garante ao menos UMA conexão: sem lista (primeira vez / versão antiga) cria a "local" (mesmo host)
// herdando o token legado `rtok` se houver. Idempotente — chamada por todo getter.
function ensureSeed(): Connection[] {
  const conns = read()
  if (conns.length > 0) return conns
  const legacy = localStorage.getItem(LEGACY_TOKEN_KEY) ?? ''
  const seed: Connection[] = [{ id: 'local', label: 'este servidor', url: '', token: legacy }]
  write(seed)
  if (!localStorage.getItem(ACTIVE_KEY)) localStorage.setItem(ACTIVE_KEY, 'local')
  return seed
}

export function listConnections(): Connection[] {
  return ensureSeed()
}

export function getActiveConnection(): Connection {
  const conns = ensureSeed()
  const id = localStorage.getItem(ACTIVE_KEY)
  return conns.find((c) => c.id === id) ?? conns[0]
}

export function setActiveConnection(id: string): void {
  localStorage.setItem(ACTIVE_KEY, id)
}

export function addConnection(input: { label: string; url: string; token: string }): Connection {
  const conns = ensureSeed()
  const conn: Connection = { id: newId(), ...normalize(input) }
  write([...conns, conn])
  setActiveConnection(conn.id) // conectou = vira a ativa (quer olhar logo esse agente)
  return conn
}

export function updateConnection(
  id: string,
  patch: Partial<Pick<Connection, 'label' | 'url' | 'token'>>,
): void {
  write(ensureSeed().map((c) => (c.id === id ? { ...c, ...normalize({ ...c, ...patch }) } : c)))
}

export function removeConnection(id: string): void {
  const rest = ensureSeed().filter((c) => c.id !== id)
  write(rest)
  if (localStorage.getItem(ACTIVE_KEY) === id && rest[0]) setActiveConnection(rest[0].id)
}

// token da conexão ATIVA (compat com o input "Token do console" do menu antigo).
export function setActiveToken(token: string): void {
  updateConnection(getActiveConnection().id, { token })
}

// tira barra final da URL (senão `${url}/executions` viraria `//executions`) e apara espaços.
function normalize(c: { label: string; url: string; token: string }): {
  label: string
  url: string
  token: string
} {
  return {
    label: c.label.trim() || 'sem nome',
    url: c.url.trim().replace(/\/+$/, ''),
    token: c.token.trim(),
  }
}
