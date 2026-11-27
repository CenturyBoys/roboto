import { useEffect, useRef, useState } from 'react'
import { deleteAccount, listAccounts, saveAccount } from '@/lib/api'
import type { ProviderAccountPublic } from '@/types'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Contas de provedor (multi-provedor, trilha O). Lista as contas (sem segredo), permite criar/editar
// (colar API key / token de assinatura) e remover. O id da conta é o PREFIXO do modelo: p/ usar a
// conta num papel, escreva "<id>,<modelo>" na aba Modelos (ex.: "anthropic,claude-sonnet-4.6").
type Kind = ProviderAccountPublic['kind']

type KindDef = {
  value: Kind
  label: string
  cred: 'api_key' | 'oauth_token'
  hint: string
  secretPrefix?: string // formato esperado da credencial (valida o "colei no provedor certo?")
  group: 'API key (gateway + motor)' | 'Assinatura (só motor)'
}

const KINDS: KindDef[] = [
  { value: 'anthropic_api', label: 'Anthropic (API key)', cred: 'api_key', hint: 'Chave sk-ant-… — serve gateway e motor.', secretPrefix: 'sk-ant-', group: 'API key (gateway + motor)' },
  { value: 'openai_api', label: 'OpenAI (API key)', cred: 'api_key', hint: 'Chave sk-… (formato OpenAI) — serve o gateway.', secretPrefix: 'sk-', group: 'API key (gateway + motor)' },
  { value: 'openrouter', label: 'OpenRouter (API key)', cred: 'api_key', hint: 'Chave sk-or-… — agregador, serve o gateway.', secretPrefix: 'sk-or-', group: 'API key (gateway + motor)' },
  {
    value: 'anthropic_subscription',
    label: 'Anthropic — assinatura (Max/Pro)',
    cred: 'oauth_token',
    hint: 'Rode `claude setup-token` na SUA máquina e cole o token aqui.',
    group: 'Assinatura (só motor)',
  },
  {
    value: 'openai_subscription',
    label: 'ChatGPT — assinatura (Codex)',
    cred: 'oauth_token',
    hint: 'Token da conta ChatGPT (Codex). O motor Codex vem numa fatia à frente.',
    group: 'Assinatura (só motor)',
  },
]

const KIND_OF = (k: Kind) => KINDS.find((x) => x.value === k) ?? KINDS[0]
const GROUPS = ['API key (gateway + motor)', 'Assinatura (só motor)'] as const

const emptyForm = { id: '', kind: 'anthropic_api' as Kind, label: '', base_url: '', secret: '' }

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

export function AccountsPanel() {
  const [accounts, setAccounts] = useState<ProviderAccountPublic[] | null>(null)
  const [form, setForm] = useState(emptyForm)
  const [editing, setEditing] = useState(false) // editar existente (id travado, segredo opcional)
  const [showSecret, setShowSecret] = useState(false)
  const [confirmDel, setConfirmDel] = useState<string | null>(null) // id aguardando 2º clique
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
    !editing &&
    !!form.secret.trim() &&
    !!kindDef.secretPrefix &&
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

  return (
    <Card>
      <CardTitle>Contas de provedor</CardTitle>
      <p className="mb-2 text-sm text-muted">
        De onde cada chamada de LLM sai. O <b>id</b> da conta é o prefixo do modelo: use{' '}
        <span className="font-mono text-foreground">id,modelo</span> na aba Modelos (ex.:{' '}
        <span className="font-mono text-foreground">anthropic,claude-sonnet-4.6</span>).
      </p>
      <div className="mb-3 flex flex-wrap gap-3 text-xs text-muted">
        <span>🔑 API key → <b className="text-foreground">gateway + motor</b></span>
        <span>🎫 assinatura → <b className="text-foreground">só motor</b> (impl)</span>
      </div>

      {accounts === null && <p className="text-muted">carregando…</p>}

      <div className="flex flex-col gap-2">
        {accounts?.map((a) => {
          const isDefault = a.id === 'openrouter'
          return (
            <div key={a.id} className="rounded-lg border border-border p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-medium">
                  {a.label || a.id}
                  <span className="font-mono text-xs opacity-60">{a.id}</span>
                  {isDefault && (
                    <span className="rounded bg-background px-1 text-[10px] uppercase text-muted">
                      padrão
                    </span>
                  )}
                </span>
                {!isDefault && (
                  <div className="flex items-center gap-1">
                    <button
                      aria-label="editar"
                      disabled={busy}
                      onClick={() => startEdit(a)}
                      className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-foreground"
                    >
                      editar
                    </button>
                    {confirmDel === a.id ? (
                      <>
                        <button
                          disabled={busy}
                          onClick={() => void remove(a.id)}
                          className="rounded px-1.5 py-0.5 text-xs text-red-300 hover:text-red-200"
                        >
                          confirmar
                        </button>
                        <button
                          disabled={busy}
                          onClick={() => setConfirmDel(null)}
                          className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-foreground"
                        >
                          cancelar
                        </button>
                      </>
                    ) : (
                      <button
                        aria-label="remover"
                        disabled={busy}
                        onClick={() => setConfirmDel(a.id)}
                        className="rounded px-1.5 py-0.5 text-xs text-muted hover:text-red-300"
                      >
                        remover
                      </button>
                    )}
                  </div>
                )}
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                <span className="text-muted">{KIND_OF(a.kind).label}</span>
                <span className="flex items-center gap-1">
                  <span className="text-muted">credencial:</span>
                  <span className={a.has_api_key || a.has_oauth_token ? 'text-green-300' : 'text-amber-400'}>
                    {a.has_oauth_token ? 'token ✓' : a.has_api_key ? 'key ✓' : 'faltando'}
                  </span>
                </span>
                <span className="flex items-center gap-1">
                  <span className="text-muted">serve:</span>
                  <CapBadge on={a.supports_gateway}>Gateway</CapBadge>
                  <CapBadge on={a.supports_engine}>Motor</CapBadge>
                </span>
                {a.base_url && <span className="font-mono text-muted opacity-60">{a.base_url}</span>}
              </div>
            </div>
          )
        })}
      </div>

      <hr className="my-3 border-border" />
      <div ref={formRef} className="rounded-lg border border-border p-3">
        <div className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">
          {editing ? `Editar conta "${form.id}"` : 'Adicionar conta'}
        </div>
        <div className="flex flex-col gap-2">
          <input
            value={form.id}
            disabled={editing}
            placeholder="id (prefixo do modelo), ex.: anthropic, max, openai"
            onChange={(e) => setForm((f) => ({ ...f, id: e.target.value }))}
            className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent disabled:opacity-50"
          />
          <select
            value={form.kind}
            onChange={(e) => setForm((f) => ({ ...f, kind: e.target.value as Kind }))}
            className="w-full rounded border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
          >
            {GROUPS.map((g) => (
              <optgroup key={g} label={g}>
                {KINDS.filter((k) => k.group === g).map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
          <p className="text-xs text-muted">{kindDef.hint}</p>
          {isSubscription && (
            <div className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-xs text-amber-300">
              ⚠ Assinatura funciona só no <b>Motor</b> (impl). Em refino/review/chat (gateway) ela é
              ignorada — use uma conta com API key nesses papéis.
            </div>
          )}
          <input
            value={form.label}
            placeholder="rótulo (opcional)"
            onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))}
            className="w-full rounded border border-border bg-background px-2 py-1 text-xs outline-none focus:border-accent"
          />
          <input
            value={form.base_url}
            placeholder="base_url (opcional — default do provedor)"
            onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))}
            className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
          />
          <div className="flex items-center gap-2">
            <input
              type={showSecret ? 'text' : 'password'}
              value={form.secret}
              placeholder={
                editing
                  ? `${kindDef.cred === 'oauth_token' ? 'token' : 'API key'} (em branco = mantém o atual)`
                  : kindDef.cred === 'oauth_token'
                    ? 'cole o token (claude setup-token)'
                    : 'cole a API key'
              }
              onChange={(e) => setForm((f) => ({ ...f, secret: e.target.value }))}
              className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-xs outline-none focus:border-accent"
            />
            <button
              type="button"
              onClick={() => setShowSecret((v) => !v)}
              className="shrink-0 rounded border border-border px-2 py-1 text-xs text-muted hover:text-foreground"
            >
              {showSecret ? 'ocultar' : 'mostrar'}
            </button>
          </div>
          {form.secret.trim() && (
            <div className={'text-xs ' + (secretLooksWrong ? 'text-amber-400' : 'text-muted')}>
              {secretLooksWrong
                ? `⚠ isso não parece uma credencial de ${kindDef.label} (esperado começar com ${kindDef.secretPrefix})`
                : `${form.secret.trim().length} caracteres`}
            </div>
          )}
          <div className="flex gap-2">
            <Button variant="default" disabled={busy} onClick={() => void submit()}>
              {busy ? 'salvando…' : editing ? 'Salvar' : 'Adicionar'}
            </Button>
            {editing && (
              <Button variant="ghost" disabled={busy} onClick={startNew}>
                cancelar
              </Button>
            )}
          </div>
        </div>
      </div>
    </Card>
  )
}
