import { useEffect, useState } from 'react'
import {
  addSecretAllowlistEntry,
  ApiError,
  getSecretAllowlist,
  removeSecretAllowlistEntry,
} from '@/lib/api'
import type { SecretAllowlistEntry } from '@/types'
import { Button } from './ui/button'
import { Card, CardTitle } from './ui/card'
import { Field } from './ui/field'
import { Input } from './ui/input'
import { useToast } from './ui/toast'

// Allowlist do secret-scan (H, #455): o secret-scan é de ALTA PRECISÃO, mas alguns formatos
// canônicos casam com valores que são PÚBLICOS por design — o caso-mãe é a Firebase Web API key
// (AIza…), que a Google documenta como NÃO-secreta e VAI no bundle do navegador. O operador marca
// aqui o valor/arquivo seguro; o harness só obedece (sem LLM). A UI NUNCA renderiza o segredo
// inteiro — só o `value_redacted` que o backend devolve. 409 (sem motor) = allowlist indisponível:
// o card degrada p/ um estado desabilitado com a explicação (não quebra).
export function SecretAllowlistControl() {
  const [entries, setEntries] = useState<SecretAllowlistEntry[] | null>(null)
  const [unavailable, setUnavailable] = useState(false) // 409: sem motor → allowlist indisponível
  const [value, setValue] = useState('')
  const [path, setPath] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  useEffect(() => {
    getSecretAllowlist()
      .then((r) => {
        setEntries(r.allowlist)
        setUnavailable(false)
      })
      .catch((e) => {
        // 409 = sem motor (allowlist indisponível) → estado desabilitado explicado; outro erro = idem
        if (e instanceof ApiError && e.status === 409) setUnavailable(true)
        setEntries([])
      })
  }, [])

  async function add() {
    if (busy || unavailable) return
    if (!note.trim()) {
      toast('Informe a nota (por que este valor/arquivo é público).', 'error')
      return
    }
    if (!value.trim() && !path.trim()) {
      toast('Informe um valor OU um caminho (glob) para liberar.', 'error')
      return
    }
    setBusy(true)
    try {
      const res = await addSecretAllowlistEntry({
        value: value.trim() || undefined,
        path: path.trim() || undefined,
        note: note.trim(),
      })
      setEntries(res.allowlist)
      setValue('') // nunca retém o valor digitado no estado após salvar
      setPath('')
      setNote('')
      toast('Entrada adicionada à allowlist ✓', 'success')
    } catch (e) {
      // surface a mensagem REAL do backend (ex.: 400 "informe um valor OU um caminho…")
      toast(e instanceof Error ? e.message : 'Erro ao adicionar à allowlist.', 'error')
    } finally {
      setBusy(false)
    }
  }

  async function remove(id: string) {
    if (busy || unavailable) return
    const prev = entries
    setBusy(true)
    try {
      const res = await removeSecretAllowlistEntry(id)
      setEntries(res.allowlist)
      toast('Entrada removida da allowlist.', 'success')
    } catch (e) {
      setEntries(prev)
      toast(e instanceof Error ? e.message : 'Erro ao remover da allowlist.', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardTitle>Allowlist do secret-scan</CardTitle>
      <p className="mb-3 text-sm text-muted">
        Alguns valores são <b>públicos por design</b> — o caso clássico é a{' '}
        <b>Firebase Web API key</b> (<code>AIza…</code>), que a Google documenta como não-secreta e{' '}
        vai no <b>bundle do navegador</b>. Marque aqui o valor (ou o arquivo) seguro para que o{' '}
        <b>secret-scan</b> pare de barrar o push por falso-positivo. O cockpit nunca mostra o{' '}
        segredo inteiro — só uma forma <b>redigida</b>.
      </p>

      {unavailable ? (
        <p className="rounded-lg border border-border bg-background px-3 py-2 text-sm text-muted">
          Allowlist indisponível (sem motor). Configure um <b>motor de execução</b> para gerir a
          allowlist do secret-scan.
        </p>
      ) : (
        <>
          {/* lista das entradas atuais */}
          {entries && entries.length > 0 ? (
            <ul className="mb-3 flex flex-col gap-2">
              {entries.map((e) => (
                <li
                  key={e.id}
                  className="flex items-start justify-between gap-2 rounded-lg border border-border bg-background px-3 py-2"
                >
                  <div className="min-w-0">
                    {/* value_redacted quando há valor; senão o path (glob). Nunca o literal. */}
                    <p className="truncate font-mono text-xs text-foreground">
                      {e.has_value ? e.value_redacted : e.path}
                    </p>
                    {e.note && <p className="mt-0.5 text-[11px] text-muted">{e.note}</p>}
                  </div>
                  <button
                    type="button"
                    onClick={() => void remove(e.id)}
                    disabled={busy}
                    aria-label={`Remover entrada ${e.has_value ? e.value_redacted : e.path}`}
                    title="Remover da allowlist"
                    className="shrink-0 rounded p-1 text-muted hover:text-destructive disabled:opacity-50"
                  >
                    🗑
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            entries !== null && (
              <p className="mb-3 text-xs text-muted">Nenhum valor liberado ainda.</p>
            )
          )}

          {/* form: value OU path (glob) + nota obrigatória */}
          <div className="flex flex-col gap-2 border-t border-border pt-3">
            <Field
              label="Valor público"
              hint="o literal EXATO a liberar (ex.: a Firebase Web API key)"
            >
              <Input
                value={value}
                onChange={(ev) => setValue(ev.target.value)}
                placeholder="AIza…"
                autoComplete="off"
              />
            </Field>
            <p className="text-center text-[11px] text-muted">— ou —</p>
            <Field
              label="Caminho (glob)"
              hint="libera os findings NAQUELE arquivo (ex.: apps/web/**/firebase*)"
            >
              <Input
                value={path}
                onChange={(ev) => setPath(ev.target.value)}
                placeholder="apps/web/**/firebase*"
                autoComplete="off"
              />
            </Field>
            <Field label="Nota" required hint="por que este valor/arquivo é público (obrigatória)">
              <Input
                value={note}
                onChange={(ev) => setNote(ev.target.value)}
                placeholder="Firebase Web API key — pública por design"
                autoComplete="off"
              />
            </Field>
            <div>
              <Button type="button" onClick={() => void add()} disabled={busy}>
                {busy ? 'salvando…' : 'Adicionar'}
              </Button>
            </div>
          </div>
        </>
      )}

      {entries === null && !unavailable && <p className="mt-2 text-xs text-muted">carregando…</p>}
    </Card>
  )
}
