import { useEffect, useRef, useState } from 'react'
import {
  ApiError,
  deleteAccount,
  getEngine,
  getModelCatalog,
  getModels,
  listAccounts,
  oauthStart,
  oauthSubmit,
  saveAccount,
  saveModels,
  setEngine,
} from '@/lib/api'
import type { EngineState } from '@/lib/api'
import type { ProviderAccountPublic, StageModel } from '@/types'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { Icon } from './ui/icon'
import { LinkActions } from './ui/link-actions'
import { useToast } from './ui/toast'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
} from './ui/dropdown-menu'

// Tela ÚNICA "Contas e modelos" (trilha O): funde as contas de provedor + o switcher de modelos,
// AGRUPADOS POR PROVEDOR. Cada provedor é uma seção com suas CONTAS (cards: papéis Gateway/Motor +
// bloqueio) e suas REGRAS DE MODELO (as etapas globais que roteiam pra ele). O id da conta é o
// prefixo do modelo: "id,modelo" roteia aquela etapa pra conta. Layout conforme o parecer de UX.

// ───────────────────────────── marca / tipos de conta ─────────────────────────────
type Kind = ProviderAccountPublic['kind']

type ProviderDef = { slug: string; name: string; color: string; kinds: Kind[] }
// ordem FIXA (não alfabética): completo → default do roteamento → terceiro (memória muscular).
const PROVIDERS: ProviderDef[] = [
  { slug: 'anthropic', name: 'Anthropic', color: 'D97757', kinds: ['anthropic_api', 'anthropic_subscription'] },
  { slug: 'openrouter', name: 'OpenRouter', color: '8B5CF6', kinds: ['openrouter'] },
  { slug: 'openai', name: 'OpenAI', color: '10A37F', kinds: ['openai_api', 'openai_subscription'] },
]
const DEFAULT_ACCOUNT_ID = 'openrouter' // conta default (OpenRouter) — não editável aqui

const brandSlug = (kind: string): string =>
  kind.startsWith('anthropic') ? 'anthropic' : kind.startsWith('openai') ? 'openai' : 'openrouter'
const providerBySlug = (slug: string): ProviderDef =>
  PROVIDERS.find((p) => p.slug === slug) ?? PROVIDERS[0]

type KindDef = { label: string; short: string; cred: 'api_key' | 'oauth_token'; hint: string; secretPrefix?: string }
const KINDS: Record<Kind, KindDef> = {
  anthropic_api: { label: 'Anthropic (API key)', short: 'API key', cred: 'api_key', hint: 'Chave sk-ant-… — serve gateway e motor.', secretPrefix: 'sk-ant-' },
  openai_api: { label: 'OpenAI (API key)', short: 'API key', cred: 'api_key', hint: 'Chave sk-… (formato OpenAI) — serve gateway e motor (via ccr).', secretPrefix: 'sk-' },
  openrouter: { label: 'OpenRouter (API key)', short: 'API key', cred: 'api_key', hint: 'Chave sk-or-… — agregador, serve gateway e motor (via ccr).', secretPrefix: 'sk-or-' },
  anthropic_subscription: { label: 'Anthropic — assinatura (Max/Pro)', short: 'Assinatura', cred: 'oauth_token', hint: 'Conecte sua assinatura Claude (Max/Pro) — só motor.' },
  openai_subscription: { label: 'ChatGPT — assinatura (Codex)', short: 'Assinatura', cred: 'oauth_token', hint: 'Token da conta ChatGPT (Codex) — só motor.' },
}
const KEY_URL: Record<string, { url: string; label: string }> = {
  anthropic: { url: 'https://console.anthropic.com/settings/keys', label: 'console.anthropic.com' },
  openai: { url: 'https://platform.openai.com/api-keys', label: 'platform.openai.com' },
  openrouter: { url: 'https://openrouter.ai/keys', label: 'openrouter.ai/keys' },
}
const SETUP_CMD: Record<string, string> = {
  anthropic_subscription: 'claude setup-token',
  openai_subscription: 'codex login',
}
const AMBER = 'f59e0b'

// ───────────────────────────── motor-binário (CLI) ─────────────────────────────
// Qual CLI roda a implementação. Escolhido no boot; trocar aqui vale no próximo restart (como JEV).
const ENGINE_LABELS: Record<string, string> = {
  claude_code: 'Claude Code',
  codex: 'Codex',
  aider: 'aider',
  '': 'sem motor',
}
const engineLabel = (v: string): string => ENGINE_LABELS[v] ?? v.replace(/_/g, ' ')
// Assinatura é PRESA ao motor-binário: OAuth do Claude só no Claude Code; ChatGPT/Codex só no Codex.
// (API key roteável — OpenRouter/OpenAI/Anthropic — serve qualquer motor via ccr/bypass/litellm.)
const ENGINE_FOR_SUBSCRIPTION: Record<string, string> = {
  anthropic_subscription: 'claude_code',
  openai_subscription: 'codex',
}

// ───────────────────────────── roteamento de modelo (prefixo) ─────────────────────────────
const prefixOf = (v: string) => (v.includes(',') ? v.split(',', 1)[0].trim() : '')
const modelPartOf = (v: string) => (v.includes(',') ? v.slice(v.indexOf(',') + 1).trim() : v.trim())

// Sugestões CURADAS de modelo por provedor — FALLBACK offline. Em runtime o painel busca o catálogo
// AO VIVO (/models/catalog) e, havendo lista do provedor, usa ELA; sem catálogo (endpoint fora,
// provedor sem conta) cai aqui. O combobox SEMPRE aceita texto livre: id desconhecido continua
// funcionando. Mantenha valores atuais — isto é dica, não lista fechada.
// Fallback OFFLINE (antes da API key): Anthropic e OpenAI só listam modelos via endpoint
// AUTENTICADO (/v1/models) — sem endpoint público. Então, enquanto não houver conta com key, o
// combobox usa esta lista curada de modelos POSSÍVEIS; assim que a conta existir, o catálogo busca
// a lista REAL e substitui. Aliases curtos (sonnet/opus/haiku) = o que a assinatura (Claude Code)
// aceita direto. Texto livre sempre vence, então um modelo fora daqui continua digitável.
const MODEL_SUGGESTIONS: Record<string, string[]> = {
  // IDs de API ATUAIS (verificados nas docs oficiais, dez/2026). Aliases curtos (sonnet/opus/haiku)
  // = o que a assinatura (Claude Code) aceita direto. Latest primeiro.
  anthropic: [
    'sonnet',
    'opus',
    'haiku',
    'claude-opus-5-5',
    'claude-sonnet-5-5',
    'claude-haiku-5-5',
    'claude-fable-5-2',
    'claude-opus-5',
    'claude-sonnet-5',
    'claude-fable-5',
    'claude-opus-4-8',
    'claude-sonnet-4-6',
    'claude-haiku-4-5',
  ],
  openrouter: [
    'qwen/qwen3-coder',
    'deepseek/deepseek-r1',
    'z-ai/glm-4.6',
    'anthropic/claude-sonnet-5.5',
    'openai/gpt-5.5',
    'google/gemini-2.5-pro',
  ],
  // OpenAI (docs oficiais, dez/2026): famílias gpt-6.x (astra/sol/terra/luna) e gpt-5.x + oss.
  openai: [
    'gpt-6.2-astra',
    'gpt-6.2-sol',
    'gpt-6.1-terra',
    'gpt-6-luna',
    'gpt-5.5',
    'gpt-5.5-pro',
    'gpt-5.4',
    'gpt-5.4-mini',
    'gpt-5.2',
    'gpt-oss-120b',
    'gpt-oss-20b',
  ],
}

// avatar com tint da marca + logo oficial servido por CDN (não self-hosted; offline/PWA cai no
// monograma via onError). Anthropic/OpenRouter vêm coloridos da simpleicons CDN. A OpenAI NÃO está
// nessa CDN (removida por marca) → usamos o SVG da simple-icons via jsdelivr (preto) com `invert`
// p/ virar branco sobre o tint. Fallback final (imagem quebrada): monograma na cor da marca.
const OPENAI_LOGO = 'https://cdn.jsdelivr.net/npm/simple-icons@14/icons/openai.svg'
function BrandAvatar({ slug, size = 32, logo = 18 }: { slug: string; size?: number; logo?: number }) {
  const p = providerBySlug(slug)
  const [failed, setFailed] = useState(false)
  const isOpenAI = p.slug === 'openai'
  const src = isOpenAI ? OPENAI_LOGO : `https://cdn.simpleicons.org/${p.slug}/${p.color}`
  return (
    <span
      style={{ backgroundColor: `#${p.color}1F`, boxShadow: `inset 0 0 0 1px #${p.color}40`, width: size, height: size }}
      className="inline-flex shrink-0 items-center justify-center rounded-lg"
    >
      {failed ? (
        <span style={{ color: `#${p.color}` }} className="font-semibold">{p.name[0]}</span>
      ) : (
        <img
          src={src}
          alt={p.name}
          width={logo}
          height={logo}
          onError={() => setFailed(true)}
          style={isOpenAI ? { filter: 'invert(1)' } : undefined}
        />
      )}
    </span>
  )
}

function SecretField(props: {
  value: string
  onChange: (v: string) => void
  placeholder: string
  show: boolean
  onToggle: () => void
  wrong: boolean
  wrongHint: string
}) {
  return (
    <div>
      <div className="relative">
        <input
          type={props.show ? 'text' : 'password'}
          value={props.value}
          placeholder={props.placeholder}
          onChange={(e) => props.onChange(e.target.value)}
          className="w-full rounded border border-border bg-background px-2 py-1 pr-9 font-mono text-xs outline-none focus:border-accent"
        />
        <button
          type="button"
          aria-label={props.show ? 'ocultar' : 'mostrar'}
          onClick={props.onToggle}
          className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
        >
          <Icon name="eye" className="h-4 w-4" />
        </button>
      </div>
      {props.value.trim() && (
        <div className={'mt-1 text-xs ' + (props.wrong ? 'text-warning' : 'text-muted')}>
          {props.wrong ? props.wrongHint : `${props.value.trim().length} caracteres`}
        </div>
      )}
    </div>
  )
}

// switch de papel: 3 estados — verde ON, cinza OFF-capaz, AUSENTE+"não disponível" se incapaz.
function RoleToggle({
  label, capable, on, disabled, hint, onToggle,
}: { label: string; capable: boolean; on: boolean; disabled: boolean; hint: string; onToggle: () => void }) {
  if (!capable) {
    return (
      <div className="flex items-center justify-between py-1" title={hint}>
        <span className="text-xs text-muted/60">{label}</span>
        <span className="text-[10px] uppercase tracking-wide text-muted/50">não disponível</span>
      </div>
    )
  }
  return (
    <div className="flex items-center justify-between py-1">
      <span className={'text-xs ' + (on ? 'text-foreground' : 'text-muted')}>{label}</span>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={`${label}: ${on ? 'ligado' : 'desligado'}`}
        disabled={disabled}
        onClick={onToggle}
        className={
          'relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-40 ' +
          (on ? 'bg-success/70' : 'bg-muted/30')
        }
      >
        <span className={'absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ' + (on ? 'left-[18px]' : 'left-0.5')} />
      </button>
    </div>
  )
}

const emptyForm = { id: '', kind: 'anthropic_api' as Kind, label: '', base_url: '', secret: '' }

export function ProvidersPanel() {
  const [accounts, setAccounts] = useState<ProviderAccountPublic[] | null>(null)
  const [stages, setStages] = useState<StageModel[] | null>(null)
  const [engine, setEngineState] = useState<EngineState | null>(null)
  // catálogo de modelos AO VIVO por slug (vazio = ainda não carregou / endpoint fora → usa o curado)
  const [catalog, setCatalog] = useState<Record<string, string[]>>({})
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [flash, setFlash] = useState('')
  const [confirmDel, setConfirmDel] = useState<string | null>(null)
  // Mapa de toggles EXPLÍCITOS do usuário (persistido). true = recolhido, false = expandido.
  // Chave AUSENTE = recolhido por padrão (primeira carga começa tudo fechado).
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem('providers.collapsed') ?? '{}') as Record<string, boolean>
    } catch {
      return {}
    }
  })
  // filtro local (client-side) por nome/slug — forward-looking p/ muitos provedores.
  const [filter, setFilter] = useState('')
  // form inline de conta: provedor-alvo (slug) + id em edição (ou null = criar). Um por vez.
  const [formSlug, setFormSlug] = useState<string | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [form, setForm] = useState(emptyForm)
  const [showSecret, setShowSecret] = useState(false)
  const [login, setLogin] = useState<{ login_id: string; url: string } | null>(null)
  const [code, setCode] = useState('')
  const [manualOpen, setManualOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  // "+ regra": provedor onde o seletor de etapa está aberto
  const [addRuleSlug, setAddRuleSlug] = useState<string | null>(null)
  const toast = useToast()

  async function reloadAccounts() {
    setAccounts((await listAccounts()).accounts)
  }
  async function load() {
    try {
      await reloadAccounts()
    } catch {
      toast('Erro ao carregar as contas (token?).', 'error')
    }
    try {
      const { stages } = await getModels()
      setStages(stages)
      setDraft(Object.fromEntries(stages.map((s) => [s.key, s.value])))
    } catch {
      toast('Erro ao carregar os modelos (token?).', 'error')
    }
    // catálogo ao vivo: best-effort — se falhar, o combobox só usa as sugestões curadas.
    try {
      const { catalog } = await getModelCatalog()
      setCatalog(catalog ?? {})
    } catch {
      // silencioso: catálogo é um plus; o fallback curado cobre.
    }
    // motor-binário: estado em execução vs salvo (restart pendente). Best-effort.
    try {
      setEngineState(await getEngine())
    } catch {
      // sem motor / endpoint indisponível → o bloco do seletor não renderiza.
    }
  }

  // troca o motor-binário: PERSISTE (vale no restart). Reusado pela auto-derivação de assinatura.
  async function switchEngine(value: string, silent = false) {
    if (engine && value === engine.saved) return engine // no-op: evita PUT desnecessário
    try {
      const next = await setEngine(value)
      setEngineState(next)
      if (!silent)
        toast(
          next.pending_restart
            ? `Motor salvo: ${engineLabel(value)} — aplica no próximo restart.`
            : `Motor: ${engineLabel(value)}.`,
          next.pending_restart ? 'warning' : 'success',
        )
      return next
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao trocar o motor.', 'error')
      return null
    }
  }
  useEffect(() => {
    void load()
  }, [])

  function toggleCollapse(slug: string) {
    setCollapsed((c) => {
      // ausente = recolhido → o 1º toque EXPANDE. Daí em diante alterna o valor explícito.
      const wasCollapsed = c[slug] ?? true
      const next = { ...c, [slug]: !wasCollapsed }
      localStorage.setItem('providers.collapsed', JSON.stringify(next))
      return next
    })
  }

  // ─── conta: provedor de cada etapa (p/ particionar as regras) ───
  function stageSlug(key: string): string {
    const prefix = prefixOf(draft[key] ?? '')
    if (!prefix) return DEFAULT_ACCOUNT_ID // sem prefixo = conta default OpenRouter
    const acc = accounts?.find((a) => a.id === prefix)
    return acc ? brandSlug(acc.kind) : DEFAULT_ACCOUNT_ID // id cru do ccr → cai no default
  }

  // aviso de escopo: a conta escolhida não serve o papel da etapa (incapaz, bloqueada ou papel off).
  function scopeWarn(stage: StageModel, value: string): string {
    const prefix = prefixOf(value)
    if (!prefix) return ''
    const acc = accounts?.find((a) => a.id === prefix)
    if (!acc) return ''
    if (stage.scope === 'gateway' && !acc.enabled_gateway)
      return acc.supports_gateway
        ? `"${acc.id}" está bloqueada ou com o papel Gateway desligado — a regra não vai aplicar.`
        : `"${acc.id}" não serve o Gateway (assinatura). Use uma conta com API key.`
    if (stage.scope === 'engine' && !acc.enabled_engine)
      return acc.supports_engine
        ? `"${acc.id}" está bloqueada ou com o papel Motor desligado — a regra não vai aplicar.`
        : `"${acc.id}" não serve o Motor.`
    return ''
  }

  // roteamento VISÍVEL de uma etapa de MOTOR a partir do rascunho ATUAL (#455): mostra p/ ONDE o
  // valor vai (assinatura/API direta × gateway), espelhando resolve_engine_auth do backend. Mantém
  // o operador ciente de que "max," ou um prefixo inválido cai no gateway, não na assinatura.
  function routingPreview(stage: StageModel): string {
    const value = (draft[stage.key] ?? '').trim() || stage.default
    if (!value) return 'default do motor (gateway)'
    const prefix = prefixOf(value)
    if (!prefix) return 'OpenRouter (gateway)'
    const model = modelPartOf(value)
    const acc = accounts?.find((a) => a.id === prefix)
    // sem conta OU sem modelo após a vírgula OU conta que não bypassa o ccr → cai no gateway
    if (!acc || !model) return 'OpenRouter (gateway)'
    if (acc.kind === 'anthropic_subscription') return `${acc.label || acc.id} (assinatura Claude) · ${model}`
    if (acc.kind === 'anthropic_api') return `${acc.label || acc.id} (API direta) · ${model}`
    return 'OpenRouter (gateway)' // openrouter/openai_api = rota do ccr → gateway
  }

  // ─── mutações de conta (salvam só o patch; segredo/omitidos preservados pelo backend) ───
  async function patchAccount(a: ProviderAccountPublic, patch: Record<string, string>) {
    if (a.id === DEFAULT_ACCOUNT_ID) return // default não é editável aqui
    setBusy(true)
    try {
      setAccounts((await saveAccount({ id: a.id, kind: a.kind, ...patch })).accounts)
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao atualizar a conta.', 'error')
    } finally {
      setBusy(false)
    }
  }
  async function remove(id: string) {
    setConfirmDel(null)
    setBusy(true)
    try {
      setAccounts((await deleteAccount(id)).accounts)
      toast('Conta removida e aplicada ao vivo.', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao remover.', 'error')
    } finally {
      setBusy(false)
    }
  }

  // ─── form de conta ───
  const kindDef = KINDS[form.kind]
  const isSubscription = form.kind.endsWith('subscription')
  const secretLooksWrong =
    !editingId && !!form.secret.trim() && !!kindDef.secretPrefix && !form.secret.trim().startsWith(kindDef.secretPrefix)

  function openForm(slug: string) {
    const p = providerBySlug(slug)
    setFormSlug(slug)
    setEditingId(null)
    setForm({ ...emptyForm, kind: p.kinds[0] })
    setShowSecret(false)
    setLogin(null)
    setCode('')
    setManualOpen(false)
    setAddRuleSlug(null)
  }
  function openEdit(a: ProviderAccountPublic) {
    setFormSlug(brandSlug(a.kind))
    setEditingId(a.id)
    setForm({ id: a.id, kind: a.kind as Kind, label: a.label, base_url: a.base_url, secret: '' })
    setShowSecret(false)
  }
  function closeForm() {
    setFormSlug(null)
    setEditingId(null)
    setForm(emptyForm)
    setLogin(null)
    setCode('')
    setManualOpen(false)
  }

  async function submitForm() {
    const id = form.id.trim()
    if (!id) return toast('Dê um id à conta (vira o prefixo do modelo).', 'error')
    if (/[,\s]/.test(id)) return toast('O id não pode ter vírgula nem espaço.', 'error')
    setBusy(true)
    try {
      const spec: Record<string, string> = { id, kind: form.kind, label: form.label }
      if (form.base_url.trim()) spec.base_url = form.base_url.trim()
      if (form.secret.trim()) spec[kindDef.cred] = form.secret.trim()
      setAccounts((await saveAccount(spec)).accounts)
      setFlash(id)
      window.setTimeout(() => setFlash(''), 1200)
      closeForm()
      toast('Conta salva e aplicada ao vivo ⚡', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao salvar a conta.', 'error')
    } finally {
      setBusy(false)
    }
  }
  async function startLogin() {
    setBusy(true)
    try {
      const res = await oauthStart()
      setLogin(res)
      // NÃO abre sozinho: o auto-open ia pro navegador default (ex.: Firefox). O painel mostra
      // "Copiar link" + "Abrir link" (LinkActions) p/ o usuário abrir onde quiser (ex.: Chrome).
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao iniciar o login.', 'error')
    } finally {
      setBusy(false)
    }
  }
  async function finishLogin() {
    if (!login || !code.trim()) return
    setBusy(true)
    try {
      const res = await oauthSubmit({
        login_id: login.login_id, code: code.trim(),
        id: form.id.trim() || 'max', label: form.label || 'Claude (assinatura)',
      })
      setAccounts(res.accounts)
      closeForm()
      toast('Assinatura conectada e salva ⚡', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Código inválido — tente de novo.', 'error')
      // 429 (rate-limit da Anthropic) é transitório e NÃO consumiu o código: MANTÉM a sessão/código
      // p/ reenviar após o cooldown, sem gerar link de novo. Só descarta em erro definitivo.
      if (!(e instanceof ApiError && e.status === 429)) {
        setLogin(null)
        setCode('')
      }
    } finally {
      setBusy(false)
    }
  }
  function copyCmd() {
    void navigator.clipboard?.writeText(SETUP_CMD[form.kind] ?? '')
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }

  // ─── regras de modelo ───
  function pickRuleAccount(key: string, accountId: string) {
    setDraft((d) => {
      const model = modelPartOf(d[key] ?? '')
      return { ...d, [key]: accountId ? `${accountId},${model}` : model }
    })
  }

  // Conta VIGENTE de um papel (o que roteia AGORA): re-prefixa TODAS as etapas do escopo p/ a conta
  // escolhida, preservando o modelo de cada uma. É um rascunho (vale no "Aplicar"). O toggle do card
  // é só a CAPACIDADE (pode servir); aqui é a escolha de quem SERVE. DEFAULT_ACCOUNT_ID → sem prefixo
  // (roteamento default canônico).
  function setRoleVigente(scope: string, accountId: string) {
    const id = accountId === DEFAULT_ACCOUNT_ID ? '' : accountId
    setDraft((d) => {
      const next = { ...d }
      for (const s of stages ?? []) {
        if (s.scope !== scope) continue
        const model = modelPartOf(d[s.key] ?? '')
        next[s.key] = id ? `${id},${model}` : model
      }
      return next
    })
  }

  // o motor-binário SEGUE o provedor: se as etapas 'engine' aplicadas apontam p/ uma ASSINATURA, o
  // CLI que ela exige é fixado nos bastidores (Claude→Claude Code, ChatGPT→Codex), valendo no restart.
  async function deriveEngineFromSubscriptions(applied: StageModel[]) {
    if (!engine) return
    const needs = new Set<string>()
    for (const s of applied) {
      if (s.scope !== 'engine') continue
      const acc = accounts?.find((a) => a.id === prefixOf(s.value))
      const need = acc ? ENGINE_FOR_SUBSCRIPTION[acc.kind] : undefined
      if (need) needs.add(need)
    }
    if (needs.size > 1) {
      toast('Assinaturas de motores diferentes em uso (Claude×ChatGPT) — só uma por vez.', 'warning')
      return
    }
    const [need] = [...needs]
    if (need && engine.saved !== need) {
      const next = await switchEngine(need, true)
      if (next)
        toast(`Motor ajustado p/ ${engineLabel(need)} — a assinatura em uso exige esse motor (aplica no restart).`, 'warning')
    }
  }
  function setRuleModel(key: string, model: string) {
    setDraft((d) => {
      const prefix = prefixOf(d[key] ?? '')
      return { ...d, [key]: prefix ? `${prefix},${model}` : model }
    })
  }
  function addRule(slug: string, stageKey: string) {
    // mapeia a etapa pra este provedor: escolhe a 1ª conta capaz do escopo dela (ou "" se default)
    const stage = stages?.find((s) => s.key === stageKey)
    const firstAcc =
      slug === DEFAULT_ACCOUNT_ID
        ? ''
        : (accounts ?? []).find(
            (a) => brandSlug(a.kind) === slug && (stage?.scope === 'engine' ? a.supports_engine : a.supports_gateway),
          )?.id ?? ''
    setDraft((d) => ({ ...d, [stageKey]: firstAcc ? `${firstAcc},` : '' }))
    setAddRuleSlug(null)
  }
  // filtro local: substring case-insensitive sobre nome/slug. Vazio = todos.
  const filterQ = filter.trim().toLowerCase()
  const visibleProviders = filterQ
    ? PROVIDERS.filter((p) => p.name.toLowerCase().includes(filterQ) || p.slug.toLowerCase().includes(filterQ))
    : PROVIDERS
  // seção aberta: filtro ativo força expandir o que casou; senão, ausente = recolhido (default).
  const isSectionOpen = (slug: string) => (filterQ ? true : collapsed[slug] === false)

  const dirty = stages?.some((s) => (draft[s.key] ?? '') !== s.value) ?? false
  const pendingRestart = stages?.some((s) => (draft[s.key] ?? '') !== s.value && !s.live) ?? false
  const pendingCount = stages?.filter((s) => (draft[s.key] ?? '') !== s.value).length ?? 0

  async function applyModels() {
    if (!stages) return
    const updates: Record<string, string> = {}
    for (const s of stages) {
      const v = draft[s.key] ?? ''
      if (v !== s.value) updates[s.key] = v
    }
    if (Object.keys(updates).length === 0) return
    setBusy(true)
    try {
      const res = await saveModels(updates)
      setStages(res.stages)
      setDraft(Object.fromEntries(res.stages.map((s) => [s.key, s.value])))
      toast(pendingRestart ? 'Aplicado — etapas de restart valem no próximo boot.' : 'Modelos aplicados ao vivo ⚡', 'success')
      // o motor segue o provedor: deriva o CLI das etapas 'engine' que passaram a usar assinatura
      await deriveEngineFromSubscriptions(res.stages)
    } catch (e) {
      // surface o MOTIVO real do backend (ex.: "max,": "informe o modelo depois da vírgula" ou
      // conta inexistente) — senão o operador configura errado e não sabe por quê (#455).
      toast(e instanceof Error && e.message ? e.message : 'Erro ao aplicar os modelos.', 'error')
    } finally {
      setBusy(false)
    }
  }

  // ───────────────────────────── render ─────────────────────────────
  if (accounts === null || stages === null) {
    return (
      <Card>
        <CardTitle>Contas e modelos</CardTitle>
        <p className="text-muted">carregando…</p>
      </Card>
    )
  }

  return (
    <Card className="relative">
      <CardTitle>Contas e modelos</CardTitle>
      <p className="mb-4 text-sm text-muted">
        Por provedor: as <b>contas</b> (credencial + papéis Gateway/Motor) e as <b>regras de modelo</b>
        {' '}(as etapas que roteiam pra ele). O <b>id</b> da conta é o prefixo:{' '}
        <span className="font-mono text-foreground">id,modelo</span>.
      </p>

      {/* quem está VIGENTE (servindo AGORA) em cada papel: o seletor escolhe entre as contas
          habilitadas (toggle ligado) e re-roteia as etapas do papel. "modelo" = o da etapa primária
          (chat/refino no Gateway; implementação no Motor). Vale no "Aplicar ao vivo". */}
      <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <RoleVigente
          title="Gateway"
          options={accounts.filter((a) => a.enabled_gateway)}
          currentId={prefixOf(draft['CHEAP_MODEL'] ?? '') || DEFAULT_ACCOUNT_ID}
          model={modelPartOf(draft['CHEAP_MODEL'] ?? '')}
          busy={busy}
          onPick={(id) => setRoleVigente('gateway', id)}
        />
        <RoleVigente
          title="Motor"
          options={accounts.filter((a) => a.enabled_engine)}
          currentId={prefixOf(draft['ROBOTO_ENGINE_MODEL'] ?? '') || DEFAULT_ACCOUNT_ID}
          model={modelPartOf(draft['ROBOTO_ENGINE_MODEL'] ?? '')}
          via={engine?.running}
          busy={busy}
          onPick={(id) => setRoleVigente('engine', id)}
        />
      </div>

      {/* fronteira: acima = papéis em uso (resumo); abaixo = provedores e suas contas/regras */}
      <div className="mb-2 text-[11px] font-medium uppercase tracking-wide text-muted">Provedores</div>
      {/* filtro local de provedores (client-side; cresce p/ Alibaba, DeepSeek, Jev, etc.) */}
      <div className="relative mb-3">
        <Icon name="search" className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
        <input
          type="text"
          value={filter}
          placeholder="filtrar provedor por nome…"
          aria-label="filtrar provedores"
          onChange={(e) => setFilter(e.target.value)}
          className="w-full rounded border border-border bg-background px-8 py-1.5 text-sm outline-none focus:border-accent"
        />
        {filter && (
          <button
            type="button"
            aria-label="limpar filtro"
            onClick={() => setFilter('')}
            className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
          >
            <Icon name="close" className="h-4 w-4" />
          </button>
        )}
      </div>

      <div className="space-y-3 pb-20">
        {visibleProviders.length === 0 && (
          <p className="text-sm text-muted">Nenhum provedor casa com “{filter}”.</p>
        )}
        {visibleProviders.map((p) => {
          const provAccounts = accounts.filter((a) => brandSlug(a.kind) === p.slug)
          const provStages = stages.filter((s) => stageSlug(s.key) === p.slug)
          const anyEnabled = provAccounts.some((a) => a.enabled_gateway || a.enabled_engine)
          const orphan = provStages.some((s) =>
            s.scope === 'gateway'
              ? !provAccounts.some((a) => a.enabled_gateway)
              : !provAccounts.some((a) => a.enabled_engine),
          )
          // OpenRouter default sempre serve o gateway → nunca "órfão" nas etapas default
          const isDefaultProvider = p.slug === DEFAULT_ACCOUNT_ID
          const status = orphan && !isDefaultProvider ? 'atencao' : anyEnabled || isDefaultProvider ? 'ativo' : provAccounts.length ? 'ocioso' : 'vazio'
          const isOpen = isSectionOpen(p.slug)
          return (
            <section key={p.slug} className="rounded-lg border border-border bg-background/30">
              {/* header */}
              <div className="flex items-center gap-2 p-3">
                <button
                  type="button"
                  aria-label={isOpen ? 'recolher' : 'expandir'}
                  onClick={() => toggleCollapse(p.slug)}
                  className="flex h-8 w-8 items-center justify-center rounded text-muted hover:text-foreground"
                >
                  {isOpen ? '▾' : '▸'}
                </button>
                <BrandAvatar slug={p.slug} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-foreground">{p.name}</span>
                    <StatusDot status={status} />
                    {/* count badges — a tela recolhida já informa quanto cada provedor tem */}
                    <span className="rounded-full bg-background px-1.5 text-[10px] text-muted" title={`${provAccounts.length} conta(s)`}>
                      {provAccounts.length} {provAccounts.length === 1 ? 'conta' : 'contas'}
                    </span>
                    <span className="rounded-full bg-background px-1.5 text-[10px] text-muted" title={`${provStages.length} regra(s) de modelo`}>
                      {provStages.length} {provStages.length === 1 ? 'regra' : 'regras'}
                    </span>
                  </div>
                </div>
                <Button variant="ghost" size="sm" onClick={() => openForm(p.slug)}>
                  <Icon name="plus" className="h-4 w-4" /> conta
                </Button>
              </div>

              {isOpen && (
                <div className="space-y-4 border-t border-border p-3">
                  {/* form inline de conta (novo/editar) */}
                  {formSlug === p.slug && (
                    <AccountFormView
                      provider={p}
                      form={form}
                      setForm={setForm}
                      editing={editingId !== null}
                      kindDef={kindDef}
                      isSubscription={isSubscription}
                      secretLooksWrong={secretLooksWrong}
                      showSecret={showSecret}
                      setShowSecret={setShowSecret}
                      busy={busy}
                      login={login}
                      code={code}
                      setCode={setCode}
                      manualOpen={manualOpen}
                      setManualOpen={setManualOpen}
                      copied={copied}
                      onCopyCmd={copyCmd}
                      onStartLogin={startLogin}
                      onFinishLogin={finishLogin}
                      onSubmit={submitForm}
                      onClose={closeForm}
                    />
                  )}

                  {/* cards de conta (flex-wrap) */}
                  {provAccounts.length === 0 && formSlug !== p.slug ? (
                    <p className="text-xs text-muted">Nenhuma conta neste provedor. Use “＋ conta”.</p>
                  ) : (
                    <div className="flex flex-wrap gap-3">
                      {provAccounts.map((a) => (
                        <AccountCard
                          key={a.id}
                          account={a}
                          flash={flash === a.id}
                          busy={busy}
                          confirmDel={confirmDel === a.id}
                          onEdit={() => openEdit(a)}
                          onAskDelete={() => setConfirmDel(a.id)}
                          onCancelDelete={() => setConfirmDel(null)}
                          onDelete={() => void remove(a.id)}
                          onToggleGateway={() => void patchAccount(a, { use_gateway: a.use_gateway ? 'false' : 'true' })}
                          onToggleEngine={() => void patchAccount(a, { use_engine: a.use_engine ? 'false' : 'true' })}
                          onToggleBlock={() => void patchAccount(a, { blocked: a.blocked ? 'false' : 'true' })}
                        />
                      ))}
                    </div>
                  )}

                  {/* regras de modelo */}
                  <div>
                    <div className="mb-2 flex items-center justify-between">
                      <span className="text-[11px] font-medium uppercase tracking-wide text-muted">
                        Etapas roteadas para {p.name}
                      </span>
                      <button
                        type="button"
                        onClick={() => setAddRuleSlug(addRuleSlug === p.slug ? null : p.slug)}
                        className="text-xs text-accent hover:underline"
                      >
                        ＋ regra
                      </button>
                    </div>

                    {addRuleSlug === p.slug && (
                      <AddRulePicker
                        stages={stages}
                        currentSlugOf={stageSlug}
                        targetSlug={p.slug}
                        onPick={(key) => addRule(p.slug, key)}
                      />
                    )}

                    {provStages.length === 0 ? (
                      <p className="text-xs text-muted">Nenhuma etapa roteia pra aqui.</p>
                    ) : (
                      <div className="space-y-2">
                        {provStages.map((s) => {
                          const value = draft[s.key] ?? ''
                          const warn = scopeWarn(s, value)
                          const isDefaultRule = isDefaultProvider && !prefixOf(value)
                          const options = accounts.filter(
                            (a) => brandSlug(a.kind) === p.slug && (s.scope === 'engine' ? a.supports_engine : a.supports_gateway),
                          )
                          // sugestões escopadas ao provedor que o prefixo aponta (ou a seção atual)
                          const prefixAcc = accounts.find((a) => a.id === prefixOf(value))
                          const suggestSlug = prefixAcc ? brandSlug(prefixAcc.kind) : p.slug
                          return (
                            <div key={s.key} className="rounded border border-border bg-background/40 p-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-medium">{s.label}</span>
                                <span className="rounded bg-background px-1 text-[10px] uppercase text-muted">
                                  {s.scope === 'engine' ? 'motor' : 'gateway'}
                                </span>
                                <span className={s.live ? 'text-[10px] text-success' : 'text-[10px] text-warning'}>
                                  {s.live ? '· ao vivo' : '· restart'}
                                </span>
                                {isDefaultRule && (
                                  <span className="rounded bg-background px-1 text-[10px] uppercase text-muted">padrão</span>
                                )}
                                <span className="flex-1" />
                                {!isDefaultRule && (
                                  <button
                                    type="button"
                                    aria-label="remover regra"
                                    title="voltar ao default (tira a etapa deste provedor)"
                                    onClick={() => setDraft((d) => ({ ...d, [s.key]: '' }))}
                                    className="text-xs text-muted hover:text-destructive"
                                  >
                                    ✕
                                  </button>
                                )}
                              </div>
                              <div className="mt-1 flex gap-1">
                                {options.length > 0 && (
                                  <select
                                    value={prefixOf(value)}
                                    onChange={(e) => pickRuleAccount(s.key, e.target.value)}
                                    className="rounded border border-border bg-background px-1 py-1 text-xs outline-none focus:border-accent"
                                    title="conta deste provedor que atende a etapa"
                                  >
                                    <option value="">{isDefaultProvider ? 'default' : 'conta…'}</option>
                                    {options.map((a) => (
                                      <option key={a.id} value={a.id}>{a.id}</option>
                                    ))}
                                  </select>
                                )}
                                <ModelCombobox
                                  value={modelPartOf(value)}
                                  placeholder={`modelo (default: ${s.default || 'do motor'})`}
                                  // catálogo ao vivo do provedor quando houver; senão, o curado.
                                  suggestions={catalog[suggestSlug] ?? MODEL_SUGGESTIONS[suggestSlug] ?? []}
                                  onChange={(m) => setRuleModel(s.key, m)}
                                />
                              </div>
                              {warn && <div className="mt-1 text-xs text-warning">⚠ {warn}</div>}
                              {/* roteamento VISÍVEL (#455): onde o motor REALMENTE vai (assinatura
                                  × gateway) — o operador vê o destino e não configura errado mudo. */}
                              {s.scope === 'engine' && (
                                <div className="mt-1 text-[11px]">
                                  <span className="text-muted">→ roteia para: </span>
                                  <span className="font-medium text-accent">{routingPreview(s)}</span>
                                </div>
                              )}
                              <div className="mt-1 text-[11px] text-muted">
                                efetivo: <span className="font-mono text-foreground">{(draft[s.key] ?? '') || s.default || '(default do motor)'}</span>
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </section>
          )
        })}
      </div>

      {/* apply bar sticky — só quando há diffs de modelo não aplicados */}
      {dirty && (
        <div className="sticky bottom-0 -mx-4 -mb-4 mt-2 flex items-center justify-between gap-3 border-t border-border bg-surface/95 px-4 py-3 backdrop-blur">
          <span className="text-xs text-muted">
            {pendingCount} {pendingCount === 1 ? 'alteração' : 'alterações'} de modelo pendente{pendingCount === 1 ? '' : 's'}
            {pendingRestart && <span className="ml-1 text-warning">· alguma exige restart</span>}
          </span>
          <Button variant="default" disabled={busy} onClick={() => void applyModels()}>
            {busy ? 'aplicando…' : 'Aplicar ao vivo'}
          </Button>
        </div>
      )}
    </Card>
  )
}

// Quadro de um PAPEL (Gateway/Motor): seletor da conta VIGENTE (a que serve AGORA) entre as contas
// habilitadas, + o modelo da etapa primária. "Motor" também mostra o CLI em execução ("via …").
function RoleVigente({
  title, options, currentId, model, via, busy, onPick,
}: {
  title: string
  options: ProviderAccountPublic[]
  currentId: string
  model: string
  via?: string
  busy: boolean
  onPick: (id: string) => void
}) {
  const current = options.find((a) => a.id === currentId)
  return (
    <div className="rounded-lg border border-border bg-background/30 p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="rounded bg-background px-1.5 text-[10px] font-medium uppercase tracking-wide text-muted">
          {title}
        </span>
        {via && (
          <span className="text-[11px] text-muted">
            via <span className="text-foreground">{engineLabel(via)}</span>
          </span>
        )}
      </div>
      {options.length === 0 ? (
        <p className="text-xs text-muted">Nenhuma conta habilitada p/ este papel (ligue o toggle num card).</p>
      ) : (
        <>
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted">Vigente:</span>
            {current && <BrandAvatar slug={brandSlug(current.kind)} size={18} logo={11} />}
            <select
              value={currentId}
              disabled={busy}
              onChange={(e) => onPick(e.target.value)}
              aria-label={`conta vigente do ${title}`}
              className="min-w-0 flex-1 rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent disabled:opacity-50"
            >
              {options.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.id} · {KINDS[a.kind].short}
                </option>
              ))}
            </select>
          </div>
          <div className="mt-1 text-[11px] text-muted">
            modelo: <span className="font-mono text-foreground">{model || '(default)'}</span>
          </div>
        </>
      )}
    </div>
  )
}

function StatusDot({ status }: { status: string }) {
  const map: Record<string, { c: string; t: string }> = {
    ativo: { c: 'bg-success', t: 'ativo' },
    ocioso: { c: 'bg-muted', t: 'ocioso' },
    atencao: { c: 'bg-warning animate-pulse', t: 'atenção' },
    vazio: { c: 'bg-muted/40', t: 'sem conta' },
  }
  const s = map[status] ?? map.vazio
  return (
    <span className="inline-flex items-center gap-1 text-[10px] text-muted">
      <span className={'h-1.5 w-1.5 rounded-full ' + s.c} />
      {s.t}
    </span>
  )
}

function AccountCard(props: {
  account: ProviderAccountPublic
  flash: boolean
  busy: boolean
  confirmDel: boolean
  onEdit: () => void
  onAskDelete: () => void
  onCancelDelete: () => void
  onDelete: () => void
  onToggleGateway: () => void
  onToggleEngine: () => void
  onToggleBlock: () => void
}) {
  const a = props.account
  const isDefault = a.id === DEFAULT_ACCOUNT_ID
  const hasCred = a.has_api_key || a.has_oauth_token
  const stripe = a.blocked ? `#${AMBER}` : hasCred ? `#${providerBySlug(brandSlug(a.kind)).color}` : `#${AMBER}`
  return (
    <div
      style={{ borderLeftColor: stripe, borderLeftWidth: 3 }}
      className={
        'flex w-full min-w-[260px] max-w-[340px] flex-1 flex-col rounded-lg border border-border bg-background/40 p-3 transition-colors ' +
        (props.flash ? 'ring-1 ring-success/40 ' : '')
      }
    >
      {a.blocked && (
        <div className="-mx-3 -mt-3 mb-2 rounded-t-lg bg-warning/15 px-3 py-1 text-[11px] text-warning">
          🔒 Bloqueada — não entra em nenhum run
        </div>
      )}
      <div className={a.blocked ? 'opacity-60' : ''}>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="truncate font-mono text-sm text-foreground">{a.id}</span>
              {isDefault && <span className="rounded bg-background px-1 text-[10px] uppercase text-muted">padrão</span>}
            </div>
            {a.label && <span className="text-xs text-muted">{a.label}</span>}
          </div>
          {!isDefault &&
            (props.confirmDel ? (
              <div className="flex items-center gap-1">
                <button disabled={props.busy} onClick={props.onDelete} className="rounded px-1.5 py-0.5 text-xs text-destructive hover:text-destructive/80">
                  confirmar
                </button>
                <button disabled={props.busy} onClick={props.onCancelDelete} className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-foreground">
                  cancelar
                </button>
              </div>
            ) : (
              <DropdownMenu>
                <DropdownMenuTrigger
                  aria-label="ações da conta"
                  disabled={props.busy}
                  className="flex h-8 w-8 items-center justify-center rounded text-lg leading-none text-muted hover:text-foreground"
                >
                  ⋯
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={props.onEdit}>Editar</DropdownMenuItem>
                  <DropdownMenuItem destructive onSelect={props.onAskDelete}>
                    Remover
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            ))}
        </div>

        <div className="mt-2 border-t border-border pt-1">
          <RoleToggle
            label="Gateway"
            capable={a.supports_gateway}
            on={a.use_gateway && a.supports_gateway}
            disabled={props.busy || a.blocked || isDefault}
            hint="OpenRouter/assinatura podem não servir o gateway cru."
            onToggle={props.onToggleGateway}
          />
          <RoleToggle
            label="Motor"
            capable={a.supports_engine}
            on={a.use_engine && a.supports_engine}
            disabled={props.busy || a.blocked || isDefault}
            hint="Motor via ccr (OpenRouter/OpenAI) ou bypass (API Anthropic / assinaturas)."
            onToggle={props.onToggleEngine}
          />
        </div>
      </div>

      {!isDefault && (
        <div className="mt-2 flex justify-end border-t border-border pt-2">
          <button
            type="button"
            disabled={props.busy}
            onClick={props.onToggleBlock}
            className={'rounded px-2 py-1 text-xs ' + (a.blocked ? 'text-success hover:text-success/80' : 'text-warning hover:text-warning/80')}
          >
            {a.blocked ? '🔓 Desbloquear' : '🔒 Bloquear conta'}
          </button>
        </div>
      )}
    </div>
  )
}

// seletor do "+ regra": lista as etapas que HOJE não roteiam p/ este provedor (mover = explícito).
function AddRulePicker(props: {
  stages: StageModel[]
  currentSlugOf: (key: string) => string
  targetSlug: string
  onPick: (key: string) => void
}) {
  const candidates = props.stages.filter((s) => props.currentSlugOf(s.key) !== props.targetSlug)
  if (candidates.length === 0)
    return <p className="mb-2 text-xs text-muted">Todas as etapas já roteiam pra aqui.</p>
  return (
    <div className="mb-2 rounded border border-accent/40 bg-accent/5 p-2">
      <div className="mb-1 text-[11px] text-muted">Mapear uma etapa para este provedor:</div>
      <div className="flex flex-wrap gap-1">
        {candidates.map((s) => (
          <button
            key={s.key}
            type="button"
            onClick={() => props.onPick(s.key)}
            className="rounded border border-border bg-background px-2 py-1 text-xs hover:border-accent"
            title={`hoje em ${props.currentSlugOf(s.key)}`}
          >
            {s.label} <span className="text-muted">(de {providerBySlug(props.currentSlugOf(s.key)).name})</span>
          </button>
        ))}
      </div>
    </div>
  )
}

// form inline de conta — reaproveita os caminhos existentes (API key + login mágico de assinatura).
function AccountFormView(props: {
  provider: ProviderDef
  form: typeof emptyForm
  setForm: React.Dispatch<React.SetStateAction<typeof emptyForm>>
  editing: boolean
  kindDef: KindDef
  isSubscription: boolean
  secretLooksWrong: boolean
  showSecret: boolean
  setShowSecret: React.Dispatch<React.SetStateAction<boolean>>
  busy: boolean
  login: { login_id: string; url: string } | null
  code: string
  setCode: (v: string) => void
  manualOpen: boolean
  setManualOpen: React.Dispatch<React.SetStateAction<boolean>>
  copied: boolean
  onCopyCmd: () => void
  onStartLogin: () => void
  onFinishLogin: () => void
  onSubmit: () => void
  onClose: () => void
}) {
  const { form, setForm, provider } = props
  const brand = provider.slug
  const key = KEY_URL[brand]
  return (
    <div className="rounded-lg border border-accent/40 bg-accent/5 p-3">
      <div className="mb-2 flex items-center justify-between">
        <span className="text-xs font-medium uppercase tracking-wide text-muted">
          {props.editing ? `Editar conta "${form.id}"` : `Nova conta ${provider.name}`}
        </span>
        <button type="button" aria-label="fechar" onClick={props.onClose} className="text-muted hover:text-foreground">
          <Icon name="close" className="h-4 w-4" />
        </button>
      </div>

      {/* kind: só quando o provedor tem mais de um (API vs assinatura) */}
      {!props.editing && provider.kinds.length > 1 && (
        <div className="mb-2 flex gap-2">
          {provider.kinds.map((k) => (
            <button
              key={k}
              type="button"
              aria-label={KINDS[k].label}
              onClick={() => setForm((f) => ({ ...f, kind: k }))}
              className={'rounded border px-2 py-1 text-xs ' + (form.kind === k ? 'border-accent text-accent' : 'border-border text-muted hover:text-foreground')}
            >
              {KINDS[k].short}
            </button>
          ))}
        </div>
      )}

      <div className="space-y-2">
        <input
          value={form.id}
          disabled={props.editing}
          placeholder="id (prefixo do modelo), ex.: max, anthropic"
          onChange={(e) => setForm((f) => ({ ...f, id: e.target.value }))}
          className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent disabled:opacity-50"
        />
        <input
          value={form.label}
          placeholder="rótulo (opcional)"
          onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))}
          className="w-full rounded border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
        />
        {!props.isSubscription && (
          <input
            value={form.base_url}
            placeholder="base_url (opcional — default do provedor)"
            onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))}
            className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
          />
        )}
      </div>

      <div className="mt-2 space-y-2">
        <p className="text-xs text-muted">{props.kindDef.hint}</p>
        {props.isSubscription && form.kind === 'anthropic_subscription' ? (
          <div className="space-y-2">
            {!props.login ? (
              <button type="button" onClick={props.onStartLogin} disabled={props.busy} className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25 disabled:opacity-50">
                {props.busy ? 'abrindo o login…' : 'Conectar assinatura Claude'}
              </button>
            ) : (
              <div className="space-y-2">
                <p className="text-xs text-muted">1) Abra o link e autorize na Claude (copie p/ abrir no navegador que quiser):</p>
                <LinkActions url={props.login.url} />
                <input
                  value={props.code}
                  onChange={(e) => props.setCode(e.target.value)}
                  placeholder="2) cole o código que a página mostrou"
                  className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
                />
                <button type="button" onClick={props.onFinishLogin} disabled={props.busy || !props.code.trim()} className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25 disabled:opacity-50">
                  {props.busy ? 'salvando…' : '3) Concluir e salvar'}
                </button>
              </div>
            )}
            <button type="button" onClick={() => props.setManualOpen((v) => !v)} className="text-[11px] text-muted hover:text-foreground">
              {props.manualOpen ? '▾ ocultar modo manual' : '▸ ou colar o token manualmente'}
            </button>
            {props.manualOpen && (
              <ManualToken {...props} />
            )}
          </div>
        ) : props.isSubscription ? (
          <ManualToken {...props} withSave />
        ) : (
          <>
            {key && (
              <a href={key.url} target="_blank" rel="noreferrer" className="inline-block text-xs text-accent hover:underline">
                obter a chave em {key.label} ↗
              </a>
            )}
            <SecretField
              value={form.secret}
              onChange={(v) => setForm((f) => ({ ...f, secret: v }))}
              placeholder={props.editing ? 'API key (em branco = mantém o atual)' : 'cole a API key'}
              show={props.showSecret}
              onToggle={() => props.setShowSecret((v) => !v)}
              wrong={props.secretLooksWrong}
              wrongHint={`⚠ não parece ${props.kindDef.label} (esperado começar com ${props.kindDef.secretPrefix})`}
            />
            <div className="flex gap-2">
              <Button variant="default" disabled={props.busy} onClick={props.onSubmit}>
                {props.busy ? 'salvando…' : props.editing ? 'Salvar' : 'Adicionar'}
              </Button>
              <Button variant="ghost" disabled={props.busy} onClick={props.onClose}>cancelar</Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function ManualToken(props: {
  form: typeof emptyForm
  setForm: React.Dispatch<React.SetStateAction<typeof emptyForm>>
  editing: boolean
  showSecret: boolean
  setShowSecret: React.Dispatch<React.SetStateAction<boolean>>
  busy: boolean
  copied: boolean
  onCopyCmd: () => void
  onSubmit: () => void
  withSave?: boolean
}) {
  return (
    <div className="space-y-2 rounded border border-border p-2">
      <button type="button" onClick={props.onCopyCmd} className="rounded border border-border px-2 py-1 font-mono text-[11px] text-muted hover:text-foreground">
        {props.copied ? 'copiado ✓' : `copiar: ${SETUP_CMD[props.form.kind] ?? ''}`}
      </button>
      <div className="text-[11px] text-muted">rode no seu terminal e cole o token:</div>
      <SecretField
        value={props.form.secret}
        onChange={(v) => props.setForm((f) => ({ ...f, secret: v }))}
        placeholder={props.editing ? 'token (em branco = mantém o atual)' : 'cole o token'}
        show={props.showSecret}
        onToggle={() => props.setShowSecret((v) => !v)}
        wrong={false}
        wrongHint=""
      />
      <Button variant="default" disabled={props.busy} onClick={props.onSubmit}>
        {props.busy ? 'salvando…' : 'Salvar token'}
      </Button>
    </div>
  )
}

// Combobox de modelo: input de texto LIVRE + dropdown de sugestões filtradas. Nunca trava num
// conjunto fixo — um id novo/desconhecido sempre vale (é só digitar). Foco abre; digitar filtra
// (substring, case-insensitive); clicar preenche; Enter/blur mantém o que está digitado; fecha no
// Escape ou clique fora. Acessível (role=combobox/listbox) e amigável no celular.
function ModelCombobox(props: {
  value: string
  placeholder: string
  suggestions: string[]
  onChange: (v: string) => void
}) {
  const [open, setOpen] = useState(false)
  // só filtra DEPOIS que o usuário digita. Ao focar um campo já preenchido (ex.: "sonnet") mostramos
  // a lista inteira — senão o valor atual esconde opus/haiku e parece que "só existe sonnet".
  const [typed, setTyped] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  // fecha ao clicar fora
  useEffect(() => {
    if (!open) return
    function onDocDown(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false)
        setTyped(false)
      }
    }
    document.addEventListener('mousedown', onDocDown)
    return () => document.removeEventListener('mousedown', onDocDown)
  }, [open])

  const q = typed ? props.value.trim().toLowerCase() : ''
  // catálogo pode ter centenas de ids: filtra por substring e CAPA o dropdown (performance + UX).
  const MAX_SHOWN = 50
  const filtered = props.suggestions.filter((m) => m.toLowerCase().includes(q) && m !== props.value)
  const matches = filtered.slice(0, MAX_SHOWN)
  const overflow = filtered.length - matches.length

  return (
    <div ref={rootRef} className="relative w-full">
      <input
        value={props.value}
        placeholder={props.placeholder}
        role="combobox"
        aria-expanded={open}
        aria-autocomplete="list"
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => {
          props.onChange(e.target.value)
          setOpen(true)
          setTyped(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            setOpen(false)
            setTyped(false)
          }
          if (e.key === 'Enter') {
            setOpen(false)
            setTyped(false)
          }
        }}
        className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
      />
      {open && matches.length > 0 && (
        <ul
          role="listbox"
          className="absolute z-20 mt-1 max-h-48 w-full overflow-auto rounded border border-border bg-surface py-1 shadow-lg"
        >
          {matches.map((m) => (
            <li key={m} role="option" aria-selected={false}>
              <button
                type="button"
                // mousedown (não click) p/ não perder antes do blur do input
                onMouseDown={(e) => {
                  e.preventDefault()
                  props.onChange(m)
                  setOpen(false)
                  setTyped(false)
                }}
                className="block w-full truncate px-2 py-1.5 text-left font-mono text-xs text-foreground hover:bg-accent/15"
              >
                {m}
              </button>
            </li>
          ))}
          {overflow > 0 && (
            <li className="px-2 py-1 text-[10px] text-muted" aria-hidden>
              +{overflow} mais — refine a busca
            </li>
          )}
        </ul>
      )}
    </div>
  )
}
