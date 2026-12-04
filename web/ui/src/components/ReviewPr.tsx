import { useEffect, useState } from 'react'
import { correctPr, listOpenPrs, reviewPr, type OpenPr } from '@/lib/api'
import { Button } from './ui/button'
import { Card, CardLabel, CardTitle } from './ui/card'
import { useToast } from './ui/toast'

// Revisar QUALQUER PR aberto (do time/bot, não só os do fleet) com o revisor deepseek (JUDGE).
// Posta o parecer como comentário no PR e mostra aqui. reviewer≠autor (D28). Lista os PRs abertos
// pra escolher (em vez de decorar o número); dá p/ digitar também.
export function ReviewPr() {
  const [num, setNum] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ approved: boolean; issues: string[]; author: string } | null>(
    null,
  )
  const [error, setError] = useState<string | null>(null)
  const [fixing, setFixing] = useState(false)
  const [prs, setPrs] = useState<OpenPr[] | null>(null)
  const toast = useToast()

  // lista os PRs abertos ao abrir a aba (falha silenciosa: dá p/ digitar o número do mesmo jeito).
  useEffect(() => {
    listOpenPrs()
      .then((r) => setPrs(r.prs))
      .catch(() => setPrs([]))
  }, [])

  // B: dispara a correção do PR conforme o review (o coder corrige no branch do PR + re-revisa).
  async function fixIt() {
    const n = Number(num)
    if (!n || fixing) return
    setFixing(true)
    try {
      const { run_id } = await correctPr(n)
      toast(`Correção disparada — execução #${run_id} (veja em Execuções)`, 'success')
    } catch {
      toast('Não consegui disparar a correção do PR.', 'error')
    } finally {
      setFixing(false)
    }
  }

  // clicar num PR da lista NÃO revisa direto (gasta budget + posta comentário no PR) — confirma antes.
  function confirmReview(n: number) {
    if (window.confirm(`Revisar o PR #${n}? O parecer é postado como comentário no PR.`)) {
      void run(n)
    }
  }

  async function run(explicit?: number) {
    const n = explicit ?? Number(num)
    if (!n || busy) return
    setNum(String(n)) // mantém o nº sincronizado (o 🔧 Corrigir usa `num`)
    setBusy(true)
    setResult(null)
    setError(null)
    try {
      const r = await reviewPr(n)
      setResult({ approved: r.approved, issues: r.issues, author: r.author })
      toast(
        r.approved ? `PR #${n}: aprovado ✅` : `PR #${n}: pediu correções 🔁 (comentado no PR)`,
        r.approved ? 'success' : 'default',
      )
    } catch {
      setError('não deu p/ revisar — PR existe? (nº/repo). O parecer também vai como comentário no PR.')
      toast('Não consegui revisar o PR — confira o número.', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Revisar PR com o fleet (deepseek)</CardTitle>
      <p className="text-xs text-muted">
        Revisa qualquer PR aberto (time ou bot) e posta o parecer como comentário no PR.
      </p>
      <div className="flex flex-wrap gap-2">
        <input
          value={num}
          onChange={(e) => setNum(e.target.value.replace(/\D/g, ''))}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void run()
          }}
          placeholder="nº do PR (ex.: 199)"
          className="w-40 rounded-lg border border-border bg-surface px-2.5 py-2 text-sm outline-none focus:border-accent"
        />
        <Button variant="default" disabled={busy} onClick={() => void run()}>
          {busy ? 'revisando…' : 'revisar PR'}
        </Button>
      </div>

      {/* lista de PRs abertos — escolher em vez de digitar */}
      <div className="space-y-1">
        <CardLabel>PRs abertos</CardLabel>
        {prs === null ? (
          <p className="text-xs text-muted">carregando…</p>
        ) : prs.length === 0 ? (
          <p className="text-xs text-muted">nenhum PR aberto no repo.</p>
        ) : (
          <ul className="space-y-1" data-testid="open-prs">
            {prs.map((pr) => (
              <li key={pr.number}>
                <button
                  onClick={() => confirmReview(pr.number)}
                  disabled={busy}
                  data-testid={`open-pr-${pr.number}`}
                  className="flex w-full items-center gap-2 rounded-lg border border-border px-3 py-2 text-left text-sm transition-colors hover:border-accent disabled:opacity-50"
                >
                  <span className="font-mono text-muted">#{pr.number}</span>
                  <span className="min-w-0 flex-1 truncate">{pr.title}</span>
                  <span className="shrink-0 text-xs text-muted">{pr.author}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {error && <p className="text-xs text-destructive">{error}</p>}
      {result && (
        <div className="space-y-1">
          <CardLabel>
            PR de <span className="text-accent">{result.author}</span> —{' '}
            {result.approved ? (
              <span className="font-bold text-success">✅ aprovado</span>
            ) : (
              <span className="font-bold text-warning">🔁 pediu correções</span>
            )}
          </CardLabel>
          {/* mostra os achados sempre que houver — inclusive quando APROVOU com ressalvas menores,
              pra dar a opção de "limpar os menores também" (a missão: PR sem bloqueador E sem menor). */}
          {result.issues.length > 0 && (
            <>
              <p className="text-xs text-muted">
                {result.approved ? 'ressalvas menores (não bloqueiam):' : 'bloqueadores a corrigir:'}
              </p>
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {result.issues.map((it, i) => (
                  <li key={i}>{it}</li>
                ))}
              </ul>
              <Button variant="default" disabled={fixing} onClick={() => void fixIt()}>
                {fixing
                  ? 'disparando…'
                  : result.approved
                    ? '🔧 Polir os menores'
                    : '🔧 Corrigir conforme o review'}
              </Button>
            </>
          )}
          <p className="text-xs text-muted">(o parecer também foi postado como comentário no PR)</p>
        </div>
      )}
    </Card>
  )
}
