import { useEffect, useMemo, useState } from 'react'
import {
  getIssueStatusMap,
  setIssueStatusMap,
  type IssueStatusMapProvider,
  type IssueStatusMapState,
} from '@/lib/api'
import { STATUS_CANONICO, STATUS_LABEL } from '@/lib/issueStatus'
import { ISSUE_PROVIDERS } from './IssueProviderControl'
import { BrandLogo } from './ui/brand-logo'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { ConfirmDialog, useConfirm } from './ui/confirm-dialog'
import { EmptyState } from './ui/empty-state'
import { ErrorState } from './ui/error-state'
import { Field } from './ui/field'
import { Input } from './ui/input'
import { useToast } from './ui/toast'

// Editor VISUAL do de→para de status das issues (RF3): cada SaaS configurado (Jira/Monday/Trello)
// nomeia os status do seu board à sua maneira; aqui o operador mapeia nome-nativo → nosso fluxo
// canônico. A mudança PERSISTE no app_config e vale no PRÓXIMO restart (o adapter em execução já
// nasceu com o mapa do boot). GitHub/native não têm de→para configurável, então não aparecem.

// linha em edição: nome nativo do board + slug canônico escolhido. `key` só p/ o React (estável
// entre re-renders; não é o nome nativo, que muda enquanto o usuário digita).
type Row = { key: string; native: string; slug: string }

// colunas do Monday (ids do board). Ordem fixa p/ a UI.
const MONDAY_COLUMNS: { field: string; label: string; hint: string }[] = [
  { field: 'status', label: 'Coluna de status', hint: 'id da coluna de status (ex.: status).' },
  { field: 'labels', label: 'Coluna de tags/labels', hint: 'id da coluna de tags (ex.: tags).' },
  { field: 'people', label: 'Coluna de pessoas', hint: 'id da coluna de pessoas (ex.: person).' },
  { field: 'body', label: 'Coluna do corpo', hint: 'id da coluna long-text do corpo.' },
]

const saasLabel = (slug: string): string => ISSUE_PROVIDERS[slug]?.label ?? slug

let _rowSeq = 0
const nextKey = (): string => `row-${++_rowSeq}`

function toRows(map: Record<string, string>): Row[] {
  return Object.entries(map).map(([native, slug]) => ({ key: nextKey(), native, slug }))
}

// estado editável de UM SaaS (rows + colunas do Monday). Separado do estado do servidor p/ o
// "Aplicar" em lote (batch-save, estilo ProvidersPanel): o rascunho acumula, a barra sticky aplica.
type Draft = { rows: Row[]; columns: Record<string, string> }

function initDraft(p: IssueStatusMapProvider): Draft {
  return { rows: toRows(p.map), columns: { ...(p.columns ?? {}) } }
}

// o rascunho difere do servidor? (habilita o "Aplicar"). Compara o mapa reconstruído + colunas.
function isDirty(draft: Draft, server: IssueStatusMapProvider): boolean {
  const built: Record<string, string> = {}
  for (const r of draft.rows) {
    const name = r.native.trim()
    if (name) built[name] = r.slug
  }
  const a = JSON.stringify(built)
  const b = JSON.stringify(server.map)
  if (a !== b) return true
  if (server.columns) {
    for (const { field } of MONDAY_COLUMNS) {
      if ((draft.columns[field] ?? '') !== (server.columns[field] ?? '')) return true
    }
  }
  return false
}

// validação local: nome nativo vazio OU duplicado bloqueia o Aplicar (mesmo contrato do backend).
function validate(rows: Row[]): string | null {
  const seen = new Set<string>()
  for (const r of rows) {
    const name = r.native.trim()
    if (!name) return 'Toda linha precisa de um nome de status do board.'
    if (seen.has(name)) return `Status do board repetido: "${name}".`
    seen.add(name)
  }
  return null
}

export function IssueStatusMapEditor() {
  const [state, setState] = useState<IssueStatusMapState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [busy, setBusy] = useState<string | null>(null) // slug em aplicação (ou null)
  const confirm = useConfirm()
  const toast = useToast()

  async function load() {
    setError(null)
    try {
      const res = await getIssueStatusMap()
      setState(res)
      setDrafts(
        Object.fromEntries(Object.entries(res.providers).map(([s, p]) => [s, initDraft(p)])),
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Erro ao carregar o de→para de status (token?).')
      setState(null)
    }
  }
  useEffect(() => {
    void load()
  }, [])

  const providerSlugs = useMemo(
    () => (state ? Object.keys(state.providers) : []),
    [state],
  )

  function setDraft(slug: string, next: Draft) {
    setDrafts((d) => ({ ...d, [slug]: next }))
  }
  function addRow(slug: string) {
    const d = drafts[slug]
    if (!d) return
    setDraft(slug, { ...d, rows: [...d.rows, { key: nextKey(), native: '', slug: 'backlog' }] })
  }
  function removeRow(slug: string, key: string) {
    const d = drafts[slug]
    if (!d) return
    setDraft(slug, { ...d, rows: d.rows.filter((r) => r.key !== key) })
  }
  function editRow(slug: string, key: string, patch: Partial<Row>) {
    const d = drafts[slug]
    if (!d) return
    setDraft(slug, {
      ...d,
      rows: d.rows.map((r) => (r.key === key ? { ...r, ...patch } : r)),
    })
  }
  function restoreDefault(slug: string) {
    const p = state?.providers[slug]
    if (!p) return
    const d = drafts[slug]
    setDraft(slug, { rows: toRows(p.default), columns: d?.columns ?? {} })
  }

  async function apply(slug: string) {
    const d = drafts[slug]
    if (!d || busy) return
    const problem = validate(d.rows)
    if (problem) {
      toast(problem, 'error')
      return
    }
    const built: Record<string, string> = {}
    for (const r of d.rows) built[r.native.trim()] = r.slug
    const columns =
      state?.providers[slug]?.columns !== undefined
        ? Object.fromEntries(MONDAY_COLUMNS.map((c) => [c.field, d.columns[c.field] ?? '']))
        : undefined
    const prev = state
    setBusy(slug)
    try {
      const res = await setIssueStatusMap(slug, { map: built, columns })
      setState(res)
      setDrafts(
        Object.fromEntries(Object.entries(res.providers).map(([s, p]) => [s, initDraft(p)])),
      )
      const p = res.providers[slug]
      if (p?.pending_restart)
        toast(`De→para de ${saasLabel(slug)} salvo — aplica no próximo restart.`, 'warning')
      else toast(`De→para de ${saasLabel(slug)} salvo.`, 'success')
    } catch (e) {
      if (prev) setState(prev)
      toast(e instanceof Error ? e.message : 'Erro ao salvar o de→para de status.', 'error')
    } finally {
      setBusy(null)
    }
  }

  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (state === null)
    return (
      <Card>
        <CardTitle>Status do board → nosso fluxo</CardTitle>
        <p className="text-sm text-muted">carregando…</p>
      </Card>
    )

  if (providerSlugs.length === 0)
    return (
      <Card>
        <CardTitle>Status do board → nosso fluxo</CardTitle>
        <EmptyState
          icon="🔗"
          title="Nenhum SaaS de issues configurado"
          hint="Configure as credenciais de Jira, Monday ou Trello e reinicie para mapear os status do board para o nosso fluxo."
        />
      </Card>
    )

  return (
    <Card>
      <CardTitle>Status do board → nosso fluxo</CardTitle>
      <p className="mb-4 text-sm text-muted">
        Cada SaaS nomeia os status do seu board à sua maneira. Aqui você mapeia o <b>nome do board</b>{' '}
        para o <b>nosso fluxo canônico</b>. A mudança <b>vale no próximo restart</b> (o adapter em
        execução já nasceu com o mapa do boot). Sem mapeamento, o fleet usa o de→para padrão do
        provedor.
      </p>
      <div className="space-y-4">
        {providerSlugs.map((slug) => {
          const server = state.providers[slug]
          const d = drafts[slug]
          if (!server || !d) return null
          const p = ISSUE_PROVIDERS[slug]
          const dirty = isDirty(d, server)
          const problem = validate(d.rows)
          const isMonday = server.columns !== undefined
          return (
            <section key={slug} className="rounded-lg border border-border bg-background/30 p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                {p?.logo ? (
                  <BrandLogo src={p.logo} label={saasLabel(slug)} className="h-5 w-5" />
                ) : (
                  <span className="text-xl leading-none">🔗</span>
                )}
                <span className="font-medium text-foreground">{saasLabel(slug)}</span>
                {server.pending_restart && (
                  <span className="text-xs text-warning">· exige restart</span>
                )}
                <span className="flex-1" />
                <button
                  type="button"
                  onClick={() => restoreDefault(slug)}
                  className="text-xs text-accent hover:underline"
                >
                  Restaurar padrão
                </button>
              </div>

              {/* linhas [nativo] → [canônico] [remover] */}
              <div className="space-y-2">
                {d.rows.length === 0 && (
                  <p className="text-xs text-muted">
                    Nenhum status mapeado — o fleet usa o de→para <b>padrão</b> deste provedor.
                  </p>
                )}
                {d.rows.map((r) => {
                  const dup =
                    r.native.trim() !== '' &&
                    d.rows.filter((x) => x.native.trim() === r.native.trim()).length > 1
                  const rowErr = r.native.trim() === '' ? 'nome vazio' : dup ? 'nome repetido' : ''
                  return (
                    <div key={r.key} className="flex items-start gap-2">
                      <div className="flex-1">
                        <Input
                          value={r.native}
                          placeholder="status no board (ex.: Working on it)"
                          aria-label="status do board"
                          aria-invalid={rowErr ? true : undefined}
                          onChange={(e) => editRow(slug, r.key, { native: e.target.value })}
                        />
                        {rowErr && <p className="mt-1 text-[11px] text-destructive">{rowErr}</p>}
                      </div>
                      <span className="pt-2 text-muted">→</span>
                      <select
                        value={r.slug}
                        aria-label="status canônico"
                        onChange={(e) => editRow(slug, r.key, { slug: e.target.value })}
                        className="rounded-lg border border-border bg-background px-2 py-2 text-sm outline-none focus:border-accent"
                      >
                        {STATUS_CANONICO.map((s) => (
                          <option key={s} value={s}>
                            {STATUS_LABEL[s]}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        aria-label={`remover ${r.native || 'linha'}`}
                        onClick={() => removeRow(slug, r.key)}
                        className="pt-1.5 text-muted hover:text-destructive"
                      >
                        ✕
                      </button>
                    </div>
                  )
                })}
              </div>
              <button
                type="button"
                onClick={() => addRow(slug)}
                className="mt-2 text-xs text-accent hover:underline"
              >
                ＋ status
              </button>

              {/* Monday: ids das colunas do board */}
              {isMonday && (
                <div className="mt-4 border-t border-border pt-3">
                  <div className="mb-2 text-[11px] font-medium uppercase tracking-wide text-muted">
                    Colunas do Monday
                  </div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {MONDAY_COLUMNS.map((c) => (
                      <Field key={c.field} label={c.label} hint={c.hint}>
                        <Input
                          value={d.columns[c.field] ?? ''}
                          placeholder={c.field}
                          onChange={(e) =>
                            setDraft(slug, {
                              ...d,
                              columns: { ...d.columns, [c.field]: e.target.value },
                            })
                          }
                        />
                      </Field>
                    ))}
                  </div>
                </div>
              )}

              {/* barra de aplicar do provedor (só quando há diffs) */}
              {dirty && (
                <div className="mt-3 flex items-center justify-between gap-3 border-t border-border pt-3">
                  <span className="text-xs text-muted">
                    Alterações não aplicadas
                    {server.pending_restart && (
                      <span className="ml-1 text-warning">· exige restart</span>
                    )}
                  </span>
                  <Button
                    variant="default"
                    disabled={busy !== null || problem !== null}
                    onClick={() => confirm.ask(() => void apply(slug))}
                  >
                    {busy === slug ? 'aplicando…' : 'Aplicar'}
                  </Button>
                </div>
              )}
            </section>
          )
        })}
      </div>

      <ConfirmDialog
        open={confirm.open}
        onOpenChange={confirm.onOpenChange}
        title="Salvar mapeamento"
        description="O de→para vale no próximo restart do fleet."
        confirmLabel="Salvar mapeamento"
        destructive={false}
        onConfirm={confirm.confirm}
      />
    </Card>
  )
}
