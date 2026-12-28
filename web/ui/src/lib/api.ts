import type {
  BreakdownItem,
  BreakdownStep,
  Costs,
  CreatedSubIssue,
  EnvMetrics,
  Execution,
  ExecutionDetail,
  FeedEvent,
  Health,
  Interaction,
  IssueDetail,
  IssueGraph,
  IssueList,
  Overview,
  PrDiff,
  ProviderAccountPublic,
  Readiness,
  RefineStep,
  SecretAllowlistEntry,
  SetupStatus,
  StageModel,
  Terminal,
} from '@/types'

import { getActiveConnection, setActiveToken } from '@/lib/connections'

// A conexão ATIVA (torre de controle, multi-backend) é a fonte da base URL + do bearer. `getToken`/
// `setToken` operam sobre ela (compat com o input "Token do console" do menu). Ver `connections.ts`.
export function getToken(): string {
  return getActiveConnection().token
}

export function setToken(token: string): void {
  setActiveToken(token)
}

export class ApiError extends Error {
  // `detail` = a mensagem `{"error": "..."}` do backend (ex.: "issue não está pronta (DoR)…" ou
  // "já há impl ativo…"), p/ a UI mostrar o motivo REAL em vez de um chute genérico.
  constructor(
    public readonly status: number,
    public readonly detail = '',
  ) {
    super(detail || `HTTP ${status}`)
  }
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  // prefixa a base da conexão ativa (''=mesmo host); remoto exige CORS no backend (próximo corte).
  const conn = getActiveConnection()
  const res = await fetch(`${conn.url}${path}`, {
    ...init,
    headers: { ...init?.headers, Authorization: `Bearer ${conn.token}` },
  })
  if (!res.ok) {
    const detail = await res
      .clone()
      .json()
      .then((b) => (b && typeof b.error === 'string' ? b.error : ''))
      .catch(() => '')
    throw new ApiError(res.status, detail)
  }
  return (await res.json()) as T
}

export const listExecutions = (opts?: { limit?: number; offset?: number; q?: string }) => {
  const p = new URLSearchParams()
  if (opts?.limit != null) p.set('limit', String(opts.limit))
  if (opts?.offset != null) p.set('offset', String(opts.offset))
  if (opts?.q) p.set('q', opts.q) // nº da issue OU da execução
  const qs = p.toString()
  return api<{ executions: Execution[] }>(`/executions${qs ? `?${qs}` : ''}`)
}
export const getExecution = (id: number) => api<ExecutionDetail>(`/executions/${id}`)
export const getCosts = () => api<Costs>('/costs')
export const getOverview = () => api<Overview>('/overview')
// Métricas de AMBIENTE (#467): disco/CPU/memória + uso do docker. Determinístico (sem LLM), barato e
// read-only — o Monitor sonda p/ ver a máquina chegando no limite ANTES de estourar (disco cheio = CI
// morta). Cada bloco pode vir null (o backend degrada quando o leitor/docker falha).
export const getEnv = () => api<EnvMetrics>('/env')
export const listIssues = () => api<IssueList>('/issues')
export const getIssue = (n: number) => api<IssueDetail>(`/issues/${n}`)
// Balcão guiado de DoR (#455): veredito DETERMINÍSTICO de prontidão (sem LLM). Gateia o Implementar
// no cockpit — DoR + bloqueadores por label + se há proposta de refino aguardando o OK humano (D30).
export const getReadiness = (n: number) => api<Readiness>(`/issues/${n}/readiness`)
// Mapa de issues (árvore/DAG): grafo que cruza as NOSSAS deps com as NATIVAS do GitHub.
export const getIssueTree = () => api<IssueGraph>('/issues/tree')
// Títulos por número (p/ a Frota): o tree só traz issues ABERTAS; isto resolve o título das FECHADAS
// (run de issue já encerrada) que senão viravam "#N" cru. Best-effort, cap de 40 por chamada.
export const getIssueTitles = (nums: number[]) =>
  api<{ titles: Record<string, string> }>(`/issues/titles?nums=${nums.join(',')}`)
// Thread-por-issue (fatia 7): feed CONTÍNUO de todos os runs de uma issue (refino→impl→review),
// em ordem; cada evento traz execution_id (fronteira de fase) + phases (run_id → agente).
export type IssuePhase = { agent: string; state: string; tokens: number; cost_usd: number }
export const getIssueEvents = (n: number) =>
  api<{ events: FeedEvent[]; phases: Record<string, IssuePhase> }>(`/issues/${n}/events`)
export const refineIssue = (n: number, transcript: [string, string][]) =>
  api<RefineStep>(`/issues/${n}/refine`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ transcript }),
  })
// Refino engine-scoped (Fatia 6/C): enfileira um run; o motor lê o repo e propõe. Devolve o run_id.
export const dispatchEngineRefine = (n: number) =>
  api<{ run_id: number }>(`/issues/${n}/refine-engine`, { method: 'POST' })
// Executar/implementar a issue PELO cockpit: enfileira run agent="impl" (coda + abre PR). 409 se a
// issue não está pronta (DoR). Local, este é o gatilho (a label é webhook/URL pública, não dispara).
export const dispatchImplement = (n: number) =>
  api<{ run_id: number }>(`/issues/${n}/implement`, { method: 'POST' })
// Driver de épico (fatia 3, #322): despacha as filhas prontas na ordem das deps, subdivide filha-
// épico, respeita o teto de budget. Não mergeia. Re-rodar pega o que destravou.
export type DriveResult = {
  epic: number
  total: number
  ready: number[]
  waiting: number[]
  to_subdivide: number[]
  dispatched: number[]
  subdivided: number[]
  epic_subdividido: number[] // sub-issues criadas destrinchando o épico-raiz (▶ auto-breakdown)
  spent_usd: number
  budget_usd: number
  budget_blocked: boolean
}
export const driveEpic = (n: number) =>
  api<DriveResult>(`/epics/${n}/drive`, { method: 'POST' })
// Resolver uma needs-human CONVERSANDO com o motor: abre uma sessão viva (agent='resolve') ancorada
// na issue e devolve o run_id p/ o cockpit abrir o Chat. Não é harness — é problem-solving com o motor.
export const resolveIssue = (n: number) =>
  api<{ run_id: number }>(`/issues/${n}/resolve`, { method: 'POST' })
// Breakdown de épico (#203): PROPÕE sub-issues esqueleto — não cria nada. 409 se não parece épico.
export const proposeBreakdown = (n: number, transcript: [string, string][]) =>
  api<BreakdownStep>(`/issues/${n}/breakdown`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ transcript }),
  })
// Materializa os itens confirmados/editados: cria as sub-issues encadeadas e linka no épico.
export const applyBreakdown = (n: number, items: BreakdownItem[]) =>
  api<{ created: CreatedSubIssue[] }>(`/issues/${n}/breakdown/apply`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ items }),
  })
// Switcher de modelo por etapa (trilha I): lê o estado e troca SEM restart (persiste no app_config).
export const getModels = () => api<{ stages: StageModel[] }>(`/models`)
export const saveModels = (updates: Record<string, string>) =>
  api<{ stages: StageModel[] }>(`/models`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ updates }),
  })
// Contas de provedor (multi-provedor, trilha O): CRUD + hot-reload. A listagem nunca traz segredo.
export const listAccounts = () =>
  api<{ accounts: ProviderAccountPublic[] }>(`/accounts`)
// Criar/atualizar: segredo em branco PRESERVA o atual (não precisa re-colar p/ trocar o label).
export const saveAccount = (spec: Record<string, string>) =>
  api<{ accounts: ProviderAccountPublic[] }>(`/accounts`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(spec),
  })
export const deleteAccount = (id: string) =>
  api<{ accounts: ProviderAccountPublic[] }>(`/accounts/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  })
// Catálogo de modelos AO VIVO por provedor (slug→ids): a lista REAL que cada endpoint publica
// (OpenRouter é a grande). Best-effort no backend; provedor sem conta elegível vem omitido.
export const getModelCatalog = () =>
  api<{ catalog: Record<string, string[]> }>(`/models/catalog`)
// Login mágico de assinatura Claude: start roda `claude setup-token` no backend e devolve o link;
// submit entrega o código colado e grava o token como conta anthropic_subscription.
export const oauthStart = () =>
  api<{ login_id: string; url: string }>(`/accounts/oauth/start`, { method: 'POST' })
export const oauthSubmit = (body: Record<string, string>) =>
  api<{ accounts: ProviderAccountPublic[] }>(`/accounts/oauth/submit`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })

// Rascunho DURÁVEL do breakdown (#203): salvo no backend → sobrevive a F5 e troca de dispositivo.
export const getBreakdownDraft = (n: number) =>
  api<{ items: BreakdownItem[] | null }>(`/issues/${n}/breakdown/draft`)
export const saveBreakdownDraft = (n: number, items: BreakdownItem[]) =>
  api<{ ok: boolean }>(`/issues/${n}/breakdown/draft`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ items }),
  })
export const deleteBreakdownDraft = (n: number) =>
  api<{ ok: boolean }>(`/issues/${n}/breakdown/draft`, { method: 'DELETE' })
// Revisar QUALQUER PR aberto (time/bot) com o revisor deepseek; posta o parecer como comentário.
export const reviewPr = (n: number) =>
  api<{ approved: boolean; issues: string[]; number: number; author: string }>(
    `/prs/${n}/review`,
    { method: 'POST' },
  )
// Corrigir um PR já aberto conforme o review (B): enfileira run agent="correct" que corrige no
// branch do PR (checkout → review → corrige → force-push → re-review). Acompanhe em Execuções.
export const correctPr = (n: number) =>
  api<{ run_id: number }>(`/prs/${n}/correct`, { method: 'POST' })
// PRs abertos do repo — pra escolher na tela de Revisar PR em vez de digitar o número.
export type OpenPr = { number: number; title: string; author: string }
export const listOpenPrs = () => api<{ repo: string; prs: OpenPr[] }>('/prs')
export const listInteractions = () => api<{ interactions: Interaction[] }>('/interactions')
export const answerInteraction = (id: number, answer: string) =>
  api<{ id: number; accepted: boolean; status: string }>(`/interactions/${id}/answer`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ answer }),
  })
export const getTerminal = (id: number) => api<Terminal>(`/executions/${id}/terminal`)
export const getPrDiff = (id: number) => api<PrDiff>(`/executions/${id}/diff`)

// Co-piloto (Fatia 5): manda mensagem pra sessão viva / interrompe. 409 = sessão não está viva.
export const steerExecution = (id: number, text: string) =>
  api<{ ok: boolean }>(`/executions/${id}/message`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ text }),
  })
export const interruptExecution = (id: number) =>
  api<{ ok: boolean }>(`/executions/${id}/interrupt`, { method: 'POST' })
export const endExecution = (id: number) =>
  api<{ ok: boolean }>(`/executions/${id}/end`, { method: 'POST' })
// Aplicar a proposta do refino na issue do GitHub (D30: corpo editável, com OK do humano).
export const getProposal = (id: number) =>
  api<{ body: string; issue_id: string }>(`/executions/${id}/proposal`)
export const applyProposal = (id: number, body: string) =>
  api<{ ok: boolean; number: number }>(`/executions/${id}/apply`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ body }),
  })
export const cancelExecution = (id: number) =>
  api<{ id: number; state: string }>(`/executions/${id}/cancel`, { method: 'POST' })
export const retryExecution = (id: number) =>
  api<{ id: number; state: string }>(`/executions/${id}/retry`, { method: 'POST' })
// H/B (#455): libera o FALSO-POSITIVO do secret-scan — adiciona os caminhos barrados à allowlist
// (por CAMINHO, nunca o valor cru), emite o evento 🔓 na timeline e reenfileira o run.
export const allowSecret = (id: number) =>
  api<{ id: number; state: string }>(`/executions/${id}/allow-secret`, { method: 'POST' })
// H (recuperação): reverte o PR da execução e reabre a issue (abre um PR de revert; merge humano).
export const revertExecution = (id: number) =>
  api<{ run_id: number; reverting_pr: number }>(`/executions/${id}/revert`, { method: 'POST' })

// Setup mode (trilha O): o daemon serve /healthz com o modo; a tela de config usa status/save.
export const getHealth = () => api<Health>('/healthz')
// Reiniciar o daemon p/ aplicar config que exige restart (#455): o processo encerra e o Docker
// (restart: unless-stopped) o traz de volta lendo o app_config salvo. O fetch pode rejeitar no meio
// (o servidor morre) — isso é ESPERADO; o front sonda /healthz até o daemon voltar e recarrega.
export const restartDaemon = () => api<{ restarting: boolean }>('/restart', { method: 'POST' })
// Saúde de UMA conexão específica (ponto verde/âmbar/vermelho do agente no sidebar) — não usa a
// conexão ativa: aponta direto pra `conn` pra sondar backends que NÃO estão selecionados.
export async function probeHealth(conn: { url: string; token: string }): Promise<Health> {
  const res = await fetch(`${conn.url}/healthz`, {
    headers: { Authorization: `Bearer ${conn.token}` },
  })
  if (!res.ok) throw new ApiError(res.status)
  return (await res.json()) as Health
}
// Régua de autonomia ao vivo (trilha O): muda o nível (careful/normal/free); persiste no app_config.
export const setAutonomy = (level: string) =>
  api<{ autonomy: string }>(`/autonomy`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ level }),
  })
// Paralelismo (WIP, trilha J): quantos runs rodam EM PARALELO. 0 = sem limite; 1 = sequencial (um
// por vez); N = no máx N concorrentes. Persiste no app_config + env (como a autonomia), mas o cap
// do laço é lido no BOOT → vale 100% no PRÓXIMO restart (a UI avisa). GET lê; POST clampa/persiste.
export type Wip = { wip_limit: number }
export const getWip = () => api<Wip>('/wip')
export const setWip = (wip_limit: number) =>
  api<Wip>('/wip', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ wip_limit }),
  })
// Flags booleanas do fleet (ao vivo). close_minors = polir menores; auto_merge = mergear PR
// aprovado+CI verde (inverte D7 "merge humano"; default off).
export type FleetFlags = { close_minors: boolean; auto_merge: boolean }
export const getFlags = () => api<FleetFlags>('/flags')
export const setFlag = (flag: Partial<FleetFlags>) =>
  api<FleetFlags>(`/flags`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(flag),
  })
export const setCloseMinors = (close_minors: boolean) => setFlag({ close_minors })
export const setAutoMerge = (auto_merge: boolean) => setFlag({ auto_merge })
// Motor-binário (CLI): Claude Code × Codex × aider. Escolhido no boot; trocar PERSISTE no app_config
// e vale no PRÓXIMO restart (como JEV) — `running` = em execução, `saved` = o que sobe no boot.
export type EngineState = {
  running: string
  saved: string
  options: string[]
  pending_restart: boolean
}
export const getEngine = () => api<EngineState>('/engine')
export const setEngine = (engine: string) =>
  api<EngineState>(`/engine`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ engine }),
  })
// Origem das issues (trilha P): github × native sempre; SaaS (jira/monday/trello) entram quando têm
// credencial (listados em `configured`). Escolhida no boot; trocar PERSISTE no app_config e vale no
// PRÓXIMO restart (como o motor) — `running` = em execução, `saved` = o que sobe no boot. `options` =
// roadmap completo (p/ renderizar todas); `configured` = as SELECIONÁVEIS agora. SaaS sem credencial
// vem em `options` mas não em `configured`; o backend recusa a troca com 400 (dica de credencial).
export type IssueProviderState = {
  running: string
  saved: string
  options: string[]
  configured: string[]
  pending_restart: boolean
}
export const getIssueProvider = () => api<IssueProviderState>('/issue-provider')
export const setIssueProvider = (value: string) =>
  api<IssueProviderState>('/issue-provider', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ value }),
  })
// Code forge (trilha Q, #456): onde vivem os PRs/CI/git — github × gitlab. EIXO SEPARADO da origem
// da issue (issue⊥PR, §8.7). Mesmo shape/semântica do IssueProviderState: `running` = em execução,
// `saved` = o que sobe no próximo restart; `options` = roadmap completo; `configured` = os
// SELECIONÁVEIS agora (github sempre; gitlab só com credencial — fiação Q5). gitlab sem credencial
// vem em `options` mas não em `configured`; o backend recusa a troca com 400 (dica de credencial).
// CREDENCIAL git (#455): mora NESTE card. `token_set` = há token configurado (UI mostra "✓ definido"
// SEM o segredo); `transport` = https (token, default) | ssh (deploy key); `ssh_key_set` = há chave
// privada (segredo, nunca ecoada); `ssh_public_key` = a pública (texto, exibida p/ Deploy key). O PUT
// aceita `token?`/`transport?`/`ssh_private_key?` (todos opcionais, só gravam se presentes) além do
// `value`; o keygen gera um par e devolve SÓ a pública.
export type ForgeState = {
  running: string
  saved: string
  options: string[]
  configured: string[]
  token_set: boolean
  transport: string
  ssh_key_set: boolean
  ssh_public_key: string
  pending_restart: boolean
}
export const getForge = () => api<ForgeState>('/forge')
export const setForge = (body: {
  value: string
  token?: string
  transport?: string
  ssh_private_key?: string
}) =>
  api<ForgeState>('/forge', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
export const genSshKey = () =>
  api<{ public_key: string }>('/forge/ssh-keygen', { method: 'POST' })
// Repositórios do fleet (#455): QUAIS repos o fleet acompanha (poll/refino/PRs). `repos` = o
// conjunto SALVO; `default` = o repo-alvo padrão; `pending_restart` = o salvo difere do que o daemon
// bootou. Editar PERSISTE no app_config e vale no PRÓXIMO restart. A CREDENCIAL git (token + SSH)
// MIGROU pro card "Code forge" (ForgeState/setForge) — aqui é SÓ a lista de repos + o default.
export type ReposState = {
  repos: string[]
  default: string
  pending_restart: boolean
}
export const getRepos = () => api<ReposState>('/repos')
export const setRepos = (body: { repos: string[]; default: string }) =>
  api<ReposState>('/repos', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
// De→para de status por SaaS (RF3): o nome nativo do board de cada SaaS → nosso slug canônico. O
// `map` é o SALVO (o que o próximo boot usa); `default` é o de→para embutido do adapter (native→
// slug); `columns` (só Monday) são os ids das 4 colunas; `pending_restart` = o salvo difere do que
// o daemon bootou. Editar PERSISTE no app_config e vale no PRÓXIMO restart (como a origem/motor).
export type IssueStatusMapProvider = {
  map: Record<string, string>
  default: Record<string, string>
  pending_restart: boolean
  columns?: Record<string, string> // só Monday: {status, labels, people, body}
}
export type IssueStatusMapState = {
  providers: Record<string, IssueStatusMapProvider>
}
export const getIssueStatusMap = () => api<IssueStatusMapState>('/issue-status-map')
export const setIssueStatusMap = (
  provider: string,
  body: { map: Record<string, string>; columns?: Record<string, string> },
) =>
  api<IssueStatusMapState>('/issue-status-map', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ provider, ...body }),
  })

// Allowlist do secret-scan (H, #455): valores/arquivos PÚBLICOS por design (ex.: a Firebase Web API
// key que vai no bundle do navegador) que o scan NÃO deve barrar. O operador marca o que é seguro;
// o backend NUNCA devolve o segredo inteiro — só `value_redacted`. 409 quando não há motor.
export const getSecretAllowlist = () =>
  api<{ allowlist: SecretAllowlistEntry[] }>('/secret-allowlist')
export const addSecretAllowlistEntry = (spec: { value?: string; path?: string; note: string }) =>
  api<{ allowlist: SecretAllowlistEntry[] }>('/secret-allowlist', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(spec),
  })
export const removeSecretAllowlistEntry = (id: string) =>
  api<{ allowlist: SecretAllowlistEntry[] }>(`/secret-allowlist/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  })

// VS Code web (code-server, #455): Ligar/Abrir/Desligar o container que edita o /work do motor
// DIRETO do cockpit (sem terminal). `running` = o container está no ar; `url` = onde abrir no
// navegador. start/stop devolvem o status NOVO (ou 500 com o motivo — ex.: sem docker no container).
export type VscodeStatus = { running: boolean; url: string }
export const getVscodeStatus = () => api<VscodeStatus>('/vscode')
export const startVscode = () => api<VscodeStatus>('/vscode/start', { method: 'POST' })
export const stopVscode = () => api<VscodeStatus>('/vscode/stop', { method: 'POST' })

export const getSetupStatus = () => api<SetupStatus>('/setup/status')
export const saveSetup = (values: Record<string, string>) =>
  api<SetupStatus & { saved: string[] }>('/setup', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ values }),
  })

// Limiares do agente de higiene (#472): disco/cache/worktree/intervalo. GET lê o estado atual;
// PUT persiste no app_config + os.environ (vale no PRÓXIMO tick, sem reiniciar o daemon).
export interface HygieneConfig {
  disk_gc_pct: number
  build_cache_cap_gb: number
  worktree_max_age_days: number
  hygiene_interval_s: number
}
export const getHygiene = () => api<HygieneConfig>('/hygiene')
export const setHygiene = (patch: Partial<HygieneConfig>) =>
  api<HygieneConfig>('/hygiene', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(patch),
  })

// Auto-update (#501): versão corrente + proposta detectada pelo tick + estado de aprovação, e a
// config (canal observado + token de pull do GHCR). O swap em si, com aprovação humana, é a #502.
export interface UpdateProposal {
  version: string
  current_version: string
  channel: string
  image_digest: string
  previous: string
  min_compatible: string
  breaking: boolean
  rollback_safe: boolean
  migrations: string[]
  html_url: string
  at: string
}
export interface UpdateApproved {
  version: string
  image_digest: string
  at: string
}
export interface UpdateState {
  current_version: string
  channel: string
  pull_token_set: boolean
  proposal: UpdateProposal | null
  approved: UpdateApproved | null
}
export const getUpdate = () => api<UpdateState>('/update')
export const setUpdateConfig = (patch: { channel?: string; ghcr_pull_token?: string }) =>
  api<{ channel: string; pull_token_set: boolean }>('/update', {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(patch),
  })
export const approveUpdate = (version: string) =>
  api<{ approved: UpdateApproved }>('/update/approve', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ version }),
  })
