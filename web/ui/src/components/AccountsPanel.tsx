import { useEffect, useRef, useState } from 'react'
import { deleteAccount, listAccounts, oauthStart, oauthSubmit, saveAccount } from '@/lib/api'
import type { ProviderAccountPublic } from '@/types'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { Icon } from './ui/icon'
import { useToast } from './ui/toast'

// Contas de provedor (multi-provedor, trilha O). Lista as contas (sem segredo), permite criar/editar
// (colar API key / token de assinatura) e remover. O id da conta é o PREFIXO do modelo: p/ usar a
// conta num papel, escreva "<id>,<modelo>" na aba Modelos (ex.: "anthropic,claude-sonnet-4.6").
type Kind = ProviderAccountPublic['kind']

type KindDef = {
  value: Kind
  label: string // único (aria-label do tile)
  short: string // nome curto exibido no tile
  cred: 'api_key' | 'oauth_token'
  hint: string
  secretPrefix?: string
  group: 'API key (gateway + motor)' | 'Assinatura (só motor)'
}

const KINDS: KindDef[] = [
  { value: 'anthropic_api', label: 'Anthropic (API key)', short: 'Anthropic', cred: 'api_key', hint: 'Chave sk-ant-… — serve gateway e motor.', secretPrefix: 'sk-ant-', group: 'API key (gateway + motor)' },
  { value: 'openai_api', label: 'OpenAI (API key)', short: 'OpenAI', cred: 'api_key', hint: 'Chave sk-… (formato OpenAI) — serve o gateway.', secretPrefix: 'sk-', group: 'API key (gateway + motor)' },
  { value: 'openrouter', label: 'OpenRouter (API key)', short: 'OpenRouter', cred: 'api_key', hint: 'Chave sk-or-… — agregador, serve o gateway.', secretPrefix: 'sk-or-', group: 'API key (gateway + motor)' },
  { value: 'anthropic_subscription', label: 'Anthropic — assinatura (Max/Pro)', short: 'Anthropic', cred: 'oauth_token', hint: 'Rode `claude setup-token` na SUA máquina e cole o token aqui.', group: 'Assinatura (só motor)' },
  { value: 'openai_subscription', label: 'ChatGPT — assinatura (Codex)', short: 'ChatGPT', cred: 'oauth_token', hint: 'Token da conta ChatGPT (Codex). O motor Codex vem numa fatia à frente.', group: 'Assinatura (só motor)' },
]

const KIND_OF = (k: Kind) => KINDS.find((x) => x.value === k) ?? KINDS[0]
const GROUPS = ['API key (gateway + motor)', 'Assinatura (só motor)'] as const

// Marca do provedor: cor estruturante (avatar tint + faixa lateral) + atalho pra credencial.
type Brand = { name: string; color: string; slug: string; keyUrl: string; keyLabel: string }
const BRAND: Record<string, Brand> = {
  anthropic: {
    name: 'Anthropic', color: 'D97757', slug: 'anthropic',
    keyUrl: 'https://console.anthropic.com/settings/keys', keyLabel: 'console.anthropic.com',
  },
  openai: {
    name: 'OpenAI', color: '10A37F', slug: 'openai',
    keyUrl: 'https://platform.openai.com/api-keys', keyLabel: 'platform.openai.com',
  },
  openrouter: {
    name: 'OpenRouter', color: '8B5CF6', slug: 'openrouter',
    keyUrl: 'https://openrouter.ai/keys', keyLabel: 'openrouter.ai/keys',
  },
}
const brandOf = (kind: string): Brand =>
  kind.startsWith('anthropic') ? BRAND.anthropic : kind.startsWith('openai') ? BRAND.openai : BRAND.openrouter

const SETUP_CMD: Record<string, string> = {
  anthropic_subscription: 'claude setup-token',
  openai_subscription: 'codex login',
}

const AMBER = 'f59e0b' // faixa/estado "sem credencial"

// Avatar com fundo tint da cor da marca + logo oficial (Simple Icons CDN). Fallback: monograma na
// cor da marca. É a peça de charme — a marca vira bloco de cor, não um favicon de 16px perdido.
function BrandAvatar({ kind, size = 36, logo = 20 }: { kind: string; size?: number; logo?: number }) {
  const b = brandOf(kind)
  const [failed, setFailed] = useState(false)
  return (
    <span
      style={{ backgroundColor: `#${b.color}1F`, boxShadow: `inset 0 0 0 1px #${b.color}40`, width: size, height: size }}
      className="inline-flex shrink-0 items-center justify-center rounded-lg"
    >
      {failed ? (
        <span style={{ color: `#${b.color}` }} className="font-semibold" >{b.name[0]}</span>
      ) : (
        <img
          src={`https://cdn.simpleicons.org/${b.slug}/${b.color}`}
          alt={b.name}
          width={logo}
          height={logo}
          onError={() => setFailed(true)}
        />
      )}
    </span>
  )
}

function CapBadge({ on, children }: { on: boolean; children: string }) {
  return (
    <span
      className={
        'rounded px-1.5 py-0.5 text-[10px] font-medium ' +
        (on ? 'bg-green-500/15 text-green-300' : 'text-muted line-through opacity-50')
      }
    >
      {children}
    </span>
  )
}

// campo de segredo (token/API key) com olho de mostrar/ocultar + contador/validação. Reusado nos
// dois caminhos (API key e o "manual" da assinatura) — um lugar só pra evitar duplicação.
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
        <div className={'mt-1 text-xs ' + (props.wrong ? 'text-amber-400' : 'text-muted')}>
          {props.wrong ? props.wrongHint : `${props.value.trim().length} caracteres`}
        </div>
      )}
    </div>
  )
}

const emptyForm = { id: '', kind: 'anthropic_api' as Kind, label: '', base_url: '', secret: '' }

export function AccountsPanel() {
  const [accounts, setAccounts] = useState<ProviderAccountPublic[] | null>(null)
  const [form, setForm] = useState(emptyForm)
  const [editing, setEditing] = useState(false)
  const [showSecret, setShowSecret] = useState(false)
  const [confirmDel, setConfirmDel] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [flash, setFlash] = useState('') // id recém-salvo (ring verde por ~1s)
  const [login, setLogin] = useState<{ login_id: string; url: string } | null>(null) // OAuth em curso
  const [code, setCode] = useState('')
  const [manualOpen, setManualOpen] = useState(false) // fallback "colar token manual" na assinatura
  const [busy, setBusy] = useState(false)
  const formRef = useRef<HTMLDivElement>(null)
  const toast = useToast()

  async function load() {
    try {
      setAccounts((await listAccounts()).accounts)
    } catch {
      toast('Erro ao carregar as contas (token?).', 'error')
    }
  }
  useEffect(() => {
    void load()
  }, [])

  const kindDef = KIND_OF(form.kind)
  const isSubscription = kindDef.group === 'Assinatura (só motor)'
  const secretLooksWrong =
    !editing && !!form.secret.trim() && !!kindDef.secretPrefix &&
    !form.secret.trim().startsWith(kindDef.secretPrefix)

  function startNew() {
    setForm(emptyForm)
    setEditing(false)
    setShowSecret(false)
  }
  function startEdit(a: ProviderAccountPublic) {
    setForm({ id: a.id, kind: a.kind, label: a.label, base_url: a.base_url, secret: '' })
    setEditing(true)
    setShowSecret(false)
    formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  async function submit() {
    const id = form.id.trim()
    if (!id) {
      toast('Dê um id à conta (vira o prefixo do modelo).', 'error')
      return
    }
    if (/[,\s]/.test(id)) {
      toast('O id não pode ter vírgula nem espaço (ele vira o prefixo "id,modelo").', 'error')
      return
    }
    setBusy(true)
    try {
      const spec: Record<string, string> = { id, kind: form.kind, label: form.label }
      if (form.base_url.trim()) spec.base_url = form.base_url.trim()
      if (form.secret.trim()) spec[kindDef.cred] = form.secret.trim()
      const res = await saveAccount(spec)
      setAccounts(res.accounts)
      startNew()
      setFlash(id)
      window.setTimeout(() => setFlash(''), 1200)
      toast('Conta salva e aplicada ao vivo ⚡', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Erro ao salvar a conta.', 'error')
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

  function copyCmd() {
    void navigator.clipboard?.writeText(SETUP_CMD[form.kind] ?? '')
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }

  async function startLogin() {
    setBusy(true)
    try {
      const res = await oauthStart() // backend roda `claude setup-token` (~alguns segundos)
      setLogin(res)
      window.open(res.url, '_blank', 'noopener') // abre pra autorizar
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
      setLogin(null)
      setCode('')
      startNew()
      toast('Assinatura conectada e salva ⚡', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Código inválido — tente de novo.', 'error')
      setLogin(null) // sessão consumida no backend → volta pro botão "Conectar" (recomeça limpo)
      setCode('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Contas de provedor</CardTitle>
      <p className="mb-2 text-sm text-muted">
        De onde cada chamada de LLM sai. O <b>id</b> da conta é o prefixo do modelo: use{' '}
        <span className="font-mono text-foreground">id,modelo</span> na aba Modelos.
      </p>
      <div className="mb-3 flex flex-wrap gap-3 text-xs text-muted">
        <span>🔑 API key → <b className="text-foreground">gateway + motor</b></span>
        <span>🎫 assinatura → <b className="text-foreground">só motor</b> (impl)</span>
      </div>

      {accounts === null && (
        <div className="flex flex-col gap-2">
          {[0, 1].map((i) => (
            <div key={i} className="flex items-center gap-3 rounded-lg border border-border p-3">
              <div className="h-9 w-9 animate-pulse rounded-lg bg-muted/20" />
              <div className="flex-1 space-y-2">
                <div className="h-3 w-32 animate-pulse rounded bg-muted/20" />
                <div className="h-2 w-48 animate-pulse rounded bg-muted/10" />
              </div>
            </div>
          ))}
        </div>
      )}

      {accounts?.length === 0 && (
        <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border py-8 text-center">
          <div className="flex -space-x-2">
            {['anthropic_api', 'openai_api', 'openrouter'].map((k) => (
              <BrandAvatar key={k} kind={k} size={32} logo={18} />
            ))}
          </div>
          <div className="text-sm font-medium text-foreground">Nenhuma conta ainda</div>
          <div className="text-xs text-muted">Adicione uma conta abaixo para rotear suas chamadas de LLM.</div>
        </div>
      )}

      <div className="flex flex-col gap-2">
        {accounts?.map((a) => {
          const isDefault = a.id === 'openrouter'
          const hasCred = a.has_api_key || a.has_oauth_token
          const stripe = hasCred ? `#${brandOf(a.kind).color}` : `#${AMBER}`
          return (
            <div
              key={a.id}
              style={{ borderLeftColor: stripe, borderLeftWidth: 3 }}
              className={
                'group flex gap-3 rounded-lg border border-border bg-background/40 p-3 transition-colors hover:bg-background/60 ' +
                (flash === a.id ? 'ring-1 ring-green-500/40' : '')
              }
            >
              <BrandAvatar kind={a.kind} />
              <div className="min-w-0 flex-1">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-foreground">
                        {a.label || brandOf(a.kind).name}
                      </span>
                      {isDefault && (
                        <span className="rounded bg-background px-1 text-[10px] uppercase text-muted">
                          padrão
                        </span>
                      )}
                    </div>
                    <span className="font-mono text-xs text-muted">{a.id}</span>
                  </div>
                  {!isDefault && (
                    <div className="flex items-center gap-1 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100">
                      {confirmDel === a.id ? (
                        <>
                          <button
                            disabled={busy} onClick={() => void remove(a.id)}
                            className="rounded px-1.5 py-0.5 text-xs text-red-300 hover:text-red-200"
                          >
                            confirmar
                          </button>
                          <button
                            disabled={busy} onClick={() => setConfirmDel(null)}
                            className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-foreground"
                          >
                            cancelar
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            aria-label="editar" disabled={busy} onClick={() => startEdit(a)}
                            className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-foreground"
                          >
                            editar
                          </button>
                          <button
                            aria-label="remover" disabled={busy} onClick={() => setConfirmDel(a.id)}
                            className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-red-300"
                          >
                            remover
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                  <span className="inline-flex items-center gap-1 rounded-md bg-background px-1.5 py-0.5">
                    <span
                      className={
                        'h-1.5 w-1.5 rounded-full ' +
                        (hasCred ? 'bg-green-400' : 'bg-amber-400 animate-pulse')
                      }
                    />
                    <span className={hasCred ? 'text-muted' : 'text-amber-400'}>
                      {a.has_oauth_token ? 'token' : a.has_api_key ? 'key' : 'sem credencial'}
                    </span>
                  </span>
                  <span className="text-border">·</span>
                  <span className="text-muted">serve</span>
                  <CapBadge on={a.supports_gateway}>Gateway</CapBadge>
                  <CapBadge on={a.supports_engine}>Motor</CapBadge>
                </div>
              </div>
            </div>
          )
        })}
      </div>

      <hr className="my-4 border-border" />
      <div ref={formRef} className="space-y-4">
        <div className="text-xs font-medium uppercase tracking-wide text-muted">
          {editing ? `Editar conta "${form.id}"` : 'Adicionar conta'}
        </div>

        {/* provedor como TILES com logo — seleção colorida na cor da marca */}
        {!editing && (
          <div className="space-y-3">
            {GROUPS.map((g) => {
              const inGroup = KINDS.filter((k) => k.group === g)
              return (
                <fieldset key={g}>
                  <legend className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-muted">
                    {g.includes('API') ? '🔑 ' : '🎫 '}{g}
                  </legend>
                  <div className={'grid gap-2 ' + (inGroup.length === 3 ? 'grid-cols-3' : 'grid-cols-2')}>
                    {inGroup.map((k) => {
                      const b = brandOf(k.value)
                      const on = form.kind === k.value
                      return (
                        <button
                          key={k.value}
                          type="button"
                          aria-label={k.label}
                          onClick={() => setForm((f) => ({ ...f, kind: k.value }))}
                          style={on ? { borderColor: `#${b.color}`, backgroundColor: `#${b.color}14` } : undefined}
                          className="relative flex items-center gap-2 rounded-lg border border-border p-2.5 text-left transition hover:border-border/70 hover:bg-background/60"
                        >
                          <BrandAvatar kind={k.value} size={28} logo={16} />
                          <span className="truncate text-xs font-medium">{k.short}</span>
                          {on && (
                            <span style={{ color: `#${b.color}` }} className="absolute right-1.5 top-1.5 text-xs">
                              ✓
                            </span>
                          )}
                        </button>
                      )
                    })}
                  </div>
                </fieldset>
              )
            })}
          </div>
        )}

        {/* identidade: nomeie a conta ANTES de conectar/colar a credencial */}
        <div className="space-y-2">
          <div>
            <input
              value={form.id}
              disabled={editing}
              placeholder="id (prefixo do modelo), ex.: anthropic, max, openai"
              onChange={(e) => setForm((f) => ({ ...f, id: e.target.value }))}
              className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent disabled:opacity-50"
            />
            <p className="mt-1 text-[11px] text-muted">
              vira o prefixo do modelo, ex.: <span className="font-mono">anthropic,claude-sonnet-4.6</span>
            </p>
          </div>
          <input
            value={form.label}
            placeholder="rótulo (opcional)"
            onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))}
            className="w-full rounded border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
          />
          {!isSubscription && (
            <input
              value={form.base_url}
              placeholder="base_url (opcional — default do provedor)"
              onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))}
              className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
            />
          )}
        </div>

        {/* credencial — UM caminho por tipo */}
        <div className="space-y-2">
          <p className="flex items-center gap-1.5 text-xs text-muted">
            <BrandAvatar kind={form.kind} size={18} logo={12} />
            {kindDef.hint}
          </p>

          {isSubscription ? (
            <>
              <div className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-xs text-amber-300">
                ⚠ Assinatura funciona só no <b>Motor</b> (impl). Em refino/review/chat (gateway) ela
                é ignorada — use uma conta com API key nesses papéis.
              </div>

              {/* login mágico = caminho ÚNICO e primário (salva sozinho ao concluir) */}
              <div className="space-y-2 rounded-lg border border-accent/40 bg-accent/5 p-2">
                <div className="text-xs font-medium text-foreground">🔗 Conectar sem terminal</div>
                {!login ? (
                  <button
                    type="button"
                    onClick={() => void startLogin()}
                    disabled={busy}
                    className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25 disabled:opacity-50"
                  >
                    {busy ? 'abrindo o login…' : 'Conectar assinatura Claude'}
                  </button>
                ) : (
                  <div className="space-y-2">
                    <a
                      href={login.url}
                      target="_blank"
                      rel="noreferrer"
                      className="block break-all text-xs text-accent hover:underline"
                    >
                      1) Abrir e autorizar na Claude ↗ (se não abriu sozinho)
                    </a>
                    <input
                      value={code}
                      onChange={(e) => setCode(e.target.value)}
                      placeholder="2) cole aqui o código que a página mostrou"
                      className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
                    />
                    <button
                      type="button"
                      onClick={() => void finishLogin()}
                      disabled={busy || !code.trim()}
                      className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25 disabled:opacity-50"
                    >
                      {busy ? 'salvando…' : '3) Concluir e salvar'}
                    </button>
                  </div>
                )}
                <div className="text-[11px] text-muted">
                  A Claude mostra um código na página após autorizar — cole acima.
                </div>

                {/* fallback escondido: colar o token na mão (p/ quem prefere o terminal) */}
                <button
                  type="button"
                  onClick={() => setManualOpen((v) => !v)}
                  className="text-[11px] text-muted hover:text-foreground"
                >
                  {manualOpen ? '▾ ocultar modo manual' : '▸ ou colar o token manualmente'}
                </button>
                {manualOpen && (
                  <div className="space-y-2 rounded border border-border p-2">
                    <button
                      type="button"
                      onClick={copyCmd}
                      className="rounded border border-border px-2 py-1 font-mono text-[11px] text-muted hover:text-foreground"
                    >
                      {copied ? 'copiado ✓' : `copiar: ${SETUP_CMD[form.kind] ?? ''}`}
                    </button>
                    <div className="text-[11px] text-muted">rode no seu terminal e cole o token:</div>
                    <SecretField
                      value={form.secret}
                      onChange={(v) => setForm((f) => ({ ...f, secret: v }))}
                      placeholder={editing ? 'token (em branco = mantém o atual)' : 'cole o token'}
                      show={showSecret}
                      onToggle={() => setShowSecret((v) => !v)}
                      wrong={false}
                      wrongHint=""
                    />
                    <Button variant="default" disabled={busy} onClick={() => void submit()}>
                      {busy ? 'salvando…' : 'Salvar token'}
                    </Button>
                  </div>
                )}
              </div>
            </>
          ) : (
            <>
              <a
                href={brandOf(form.kind).keyUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-block text-xs text-accent hover:underline"
              >
                obter a chave em {brandOf(form.kind).keyLabel} ↗
              </a>
              <SecretField
                value={form.secret}
                onChange={(v) => setForm((f) => ({ ...f, secret: v }))}
                placeholder={editing ? 'API key (em branco = mantém o atual)' : 'cole a API key'}
                show={showSecret}
                onToggle={() => setShowSecret((v) => !v)}
                wrong={secretLooksWrong}
                wrongHint={`⚠ não parece ${kindDef.label} (esperado começar com ${kindDef.secretPrefix})`}
              />
              <Button variant="default" disabled={busy} onClick={() => void submit()}>
                {busy ? 'salvando…' : editing ? 'Salvar' : 'Adicionar'}
              </Button>
            </>
          )}
        </div>

        {editing && (
          <Button variant="ghost" disabled={busy} onClick={startNew}>
            cancelar
          </Button>
        )}
      </div>
    </Card>
  )
}
