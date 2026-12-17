// Espelha o JSON do console (src/roboto/web/console.py). Contrato estável = a API; a UI consome.

export interface Execution {
  id: number
  tenant: string
  repo: string
  issue_id: string
  agent: string
  state: string
  attempt: number
  created_at: string
  updated_at: string
  live?: boolean // sessão interativa viva (co-piloto/resolução) — mostra "ao vivo" em vez de "queued"
  parent_issue?: string | null // review/correct: issue-mãe do PR (agrupa sob ela no mapa) (#455)
}

export interface Session {
  id: number
  engine: string
  native_session_id: string | null
  state: string
}

export interface Interaction {
  id: number
  execution_id: number
  kind: string
  prompt: string
  options: string[]
  status: string
  answer: string | null
  answered_by: string | null
}

export interface LlmCall {
  run_id: number
  model: string
  tier: string
  tokens_in: number
  tokens_out: number
  cost_usd: number
  at: string
}

export interface Money {
  tokens: number
  cost_usd: number
}

export interface ToolUsage {
  total: number
  by_category: Record<string, number>
  efficiency: number | null
}

export interface Risk {
  level: 'baixo' | 'medio' | 'alto'
  reasons: string[]
}

export interface ExecutionDetail {
  execution: Execution
  sessions: Session[]
  interactions: Interaction[]
  cost: Money
  tool_usage: ToolUsage
  risk: Risk
  live: boolean
  secret_blocked?: boolean // run falhou barrado pelo secret-scan → oferece liberação humana
  secret_paths?: string[] // arquivos barrados (um caminho não é segredo) p/ o balão da timeline (#455)
}

export interface Budget {
  spent_usd: number
  cap_usd: number
  pct: number
  alert: boolean
  over: boolean
  month_start: string
}

export interface Costs {
  calls: LlmCall[]
  totals: Money
  by_execution: ({ run_id: number } & Money)[]
  budget: Budget
}

export interface Overview {
  by_state: Record<string, number>
  total: number
  active: number
  wip_limit: number
  queued: number
  waiting: number
  failed: number
  done: number
  dead_letters: number
  budget: Budget
}

// Monitor de AMBIENTE (#467): saúde da máquina num golpe — disco/CPU/memória + uso do docker. Cada
// bloco pode vir null (o backend degrada quando o leitor falha; disco também, embora raro). O cockpit
// mostra o que tem e sinaliza "sem dado" no resto. Tamanhos em GB; percentuais 0..100.
export interface DiskMetrics {
  total_gb: number
  used_gb: number
  free_gb: number
  percent: number
}
export interface CpuMetrics {
  percent: number | null
  cores: number | null
  load1: number | null
}
export interface MemoryMetrics {
  total_gb: number | null
  used_gb: number | null
  percent: number | null
}
export interface DockerMetrics {
  images_gb: number | null
  build_cache_gb: number | null
  volumes_gb: number | null
  reclaimable_gb: number | null
}
// Última limpeza do agente de higiene (#472): quando o disco apertou (≥ limiar), o fleet rodou o
// GC do docker + reaper de worktrees. null = nunca rodou. `at` = ISO 8601; `freed_gb` = GB
// liberados; `summary` = resumo curto p/ o Monitor mostrar ("🧹 Última limpeza…").
export interface LastGc {
  at: string
  freed_gb: number
  summary: string
}
export interface EnvMetrics {
  disk: DiskMetrics | null
  cpu: CpuMetrics
  memory: MemoryMetrics
  docker: DockerMetrics
  last_gc: LastGc | null
}

export interface PrDiff {
  number: number | null
  url: string | null
  diff: string
}

export interface Issue {
  number: number
  title: string
  labels: string[]
}

export interface IssueList {
  repo: string
  issues: Issue[]
  note?: string
  error?: string
}

export interface Dor {
  ready: boolean
  missing: string[]
}

export interface IssueDetail {
  number: number
  title: string
  body: string
  dor: Dor
}

// Balcão guiado de DoR (#455): veredito determinístico de prontidão da issue (GET /issues/{n}/
// readiness). `blockers` = o MESMO gate por label que barra o implementar (ex.: status:blocked);
// `has_pending_proposal`/`pending_execution_id` = há um refino COMPLETO aguardando o OK humano (D30).
export interface ReadinessBlocker {
  label: string
  detail?: string
}

export interface Readiness {
  ready: boolean
  missing: string[]
  blockers: ReadinessBlocker[]
  has_pending_proposal: boolean
  pending_execution_id?: number | null
  epic_hint?: boolean // parece épico (várias entregas) — sugere destrinchar em vez de 1 issue (#455)
  auto_applied?: boolean // o DoR foi aplicado AUTOMATICAMENTE pelo sistema (autonomia free) (#455)
}

export interface RefineStep {
  question: string | null
  draft: { title: string; body: string } | null
  dor?: Dor
}

// Breakdown de épico (#203): item esqueleto proposto + resposta dos endpoints.
export interface BreakdownItem {
  title: string
  points: string[]
  depends_on_prev: boolean
  depends_on_index?: number | null
}

export interface BreakdownStep {
  question: string | null
  items: BreakdownItem[] | null
  // avisos do gate determinístico de cobertura (épico arquitetural sem pesquisa/ADR, sem UI, etc.)
  warnings?: string[]
}

export interface CreatedSubIssue {
  number: number
  url: string
  title: string
}

// Contas de provedor (multi-provedor, trilha O): forma pública (sem segredo) vinda de redacted().
export interface ProviderAccountPublic {
  id: string
  kind: string
  label: string
  base_url: string
  has_api_key: boolean
  has_oauth_token: boolean
  supports_gateway: boolean // capacidade dura (kind + credencial) — pode servir o gateway?
  supports_engine: boolean // idem — pode servir o motor?
  // controle do operador (trilha O): bloquear a conta e escolher os papéis que ela aceita.
  blocked: boolean
  use_gateway: boolean // operador liberou p/ gateway? (só vale onde supports_gateway)
  use_engine: boolean // operador liberou p/ motor? (só vale onde supports_engine)
  enabled_gateway: boolean // = supports_gateway && !blocked && use_gateway → é o que ROTEIA
  enabled_engine: boolean // = supports_engine && !blocked && use_engine
}

// switcher de modelo por etapa (trilha I): troca sem restart
export interface EngineAccountOption {
  id: string // prefixo do modelo (<id>,<modelo>)
  label: string
  kind: string
}
export interface StageModel {
  key: string
  label: string
  default: string
  value: string // override salvo ("" = usa o default)
  effective: string // modelo que vale hoje
  live: boolean // aplica sem restart? (JEV = false)
  scope: 'gateway' | 'engine' // plano que consome a etapa (assinatura só vale em 'engine')
  // etapas de MOTOR (#455): contas de motor p/ o dropdown + o roteamento VISÍVEL do valor atual
  // (ex.: "max (assinatura Claude) · sonnet" ou "OpenRouter (gateway)"). Ausente = etapa de gateway.
  is_engine?: boolean
  engine_accounts?: EngineAccountOption[]
  routing?: string
}

// Mapa de issues (árvore/DAG): cruza as NOSSAS deps (épico/depende-de) com as NATIVAS do GitHub.
export interface IssueGraphNode {
  number: number
  title: string
  labels: string[]
  is_epic: boolean
  state: string | null
}

export type IssueEdgeKind = 'epic-child' | 'depends-on' | 'subissue-native' | 'xref'

export interface IssueGraphEdge {
  from: number
  to: number
  kind: IssueEdgeKind
}

export interface IssueGraph {
  repo: string
  nodes: IssueGraphNode[]
  edges: IssueGraphEdge[]
  has_cycle: boolean
  note?: string
  error?: string
  // driver: autonomia atual + issues com run ATIVO (acende o ▶ driver no épico sendo avançado).
  driver?: { autonomy: string; active_issues: number[] }
}

export interface Terminal {
  terminal_url: string | null
  note?: string
}

export interface Health {
  ok: boolean
  mode: 'setup' | 'running'
  engine?: string // ROBOTO_ENGINE; '' = sem motor → runs ficam na fila (#277)
  autonomy?: string // régua de autonomia atual (careful/normal/free)
  wip_limit?: number // paralelismo (J): 0 = sem limite; 1 = sequencial; N = máx N concorrentes
}

export interface SetupStatus {
  configured: boolean
  missing: string[]
  present: string[]
}

// Allowlist do secret-scan (H, #455): entrada PÚBLICA (value OU path glob) marcada como segura pelo
// humano. O backend NUNCA devolve o segredo inteiro — só `value_redacted` (+ `has_value` p/ a UI
// saber que há um valor ainda que redigido). Um `path` glob libera NAQUELE arquivo; um valor, exato.
export interface SecretAllowlistEntry {
  id: string
  value_redacted: string
  has_value: boolean
  path: string
  note: string
}

export interface FeedEvent {
  id: number
  kind: 'message' | 'tool_call' | 'user'
  text: string
  tool: string
  at: string
  author?: string // quem produziu: worker | system | human | manager (default worker no backend)
  execution_id?: number // thread-por-issue (fatia 7): qual run produziu — marca a fronteira de fase
}
