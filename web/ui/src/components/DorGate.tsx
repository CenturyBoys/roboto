import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ApiError,
  applyProposal,
  dispatchEngineRefine,
  dispatchImplement,
  getHealth,
  getProposal,
  getReadiness,
} from '@/lib/api'
import type { AutonomyLevel } from '@/lib/autonomy'
import type { Dor } from '@/types'
import { MarkdownView } from './MarkdownView'
import { Button } from './ui/button'
import { Card, CardLabel } from './ui/card'
import { ConfirmDialog, useConfirm } from './ui/confirm-dialog'
import { useToast } from './ui/toast'

// Balcão GUIADO de DoR (#455). Substitui os dois botões sempre-ligados por um fluxo ESCALONADO,
// gateado pela prontidão (Definition of Ready) da issue. O veredito do DoR JÁ chega no getIssue
// (prop `dor`) — a tira de status mostra na hora, sem clique pra "validar". O botão primário é o
// PRÓXIMO passo certo: issue incompleta → "Refinar primeiro" (não Implementar); issue pronta →
// "Implementar". A autonomia (careful/normal/free) só afeta o passo de APLICAR a proposta (D30) —
// Implementar e merge continuam humanos (D7). Ver o PARECER de UX da #455.

// Estado DERIVADO (não é 2ª fonte de verdade): calculado a cada render a partir do DoR + do run de
// refino/impl em voo + de haver proposta pendente.
type FlowState =
  | 'carregando'
  | 'erro_carga'
  | 'dor_aprovado'
  | 'dor_reprovado'
  | 'refinando'
  | 'proposta_pendente'
  | 'implementando'

type PendingProposal = { executionId: number; body: string }

// copy pt-BR (final) da tira de status: "<ícone> <rótulo do estado> · <frase de ação curta>".
const STRIP: Record<FlowState, { icon: string; tone: string; label: string }> = {
  carregando: { icon: '⟳', tone: 'text-info', label: 'Verificando a prontidão da issue…' },
  erro_carga: { icon: '✗', tone: 'text-warning', label: 'Não consegui carregar a prontidão da issue.' },
  dor_aprovado: { icon: '✓', tone: 'text-success', label: 'Pronto para implementar · DoR completo' },
  dor_reprovado: { icon: '✗', tone: 'text-warning', label: 'DoR incompleto · falta preencher a issue' },
  refinando: { icon: '⟳', tone: 'text-info', label: 'Em análise · o motor está lendo o repositório e propondo' },
  proposta_pendente: { icon: '●', tone: 'text-info', label: 'Proposta pronta · revise e aplique (seu OK)' },
  implementando: { icon: '▶', tone: 'text-info', label: 'Implementando · codando e abrindo o PR' },
}

const IMPL_BLOCKED_TIP = 'Complete o DoR antes de implementar.'

// 1ª letra maiúscula sem reescrever a string do backend ("seção 'Contexto'" → "Seção 'Contexto'").
function capFirst(s: string): string {
  return s.length ? s[0].toUpperCase() + s.slice(1) : s
}

export function DorGate({
  number,
  dor,
  autonomy,
  onDispatchRun,
  onRefreshIssue,
  pendingProposal = null,
}: {
  number: number
  // STANDALONE (ExecDetail, #455): `dor`/`autonomy` são OPCIONAIS — se ausentes, o balcão se
  // auto-abastece (getReadiness/getHealth) a partir do `number`. Quando VÊM (IssueRefine), usa-os
  // direto (sem fetch redundante) — comportamento idêntico ao anterior.
  dor?: Dor
  autonomy?: AutonomyLevel
  // callbacks opcionais: no-op se ausentes (standalone pode não ter o que recarregar/abrir).
  onDispatchRun?: (runId: number) => void
  onRefreshIssue?: () => void
  pendingProposal?: PendingProposal | null
}) {
  const toast = useToast()
  const confirm = useConfirm()
  const dispatchRun = onDispatchRun ?? (() => {})
  const refreshIssue = onRefreshIssue ?? (() => {})
  // ação em voo (guarda contra duplo-clique) + id do run de refino em andamento.
  const [action, setAction] = useState<null | 'refine' | 'impl' | 'apply'>(null)
  const [refineRunId, setRefineRunId] = useState<number | null>(null)
  // proposta detectada (via endpoint ou fallback getProposal); prop externa tem prioridade inicial.
  const [pending, setPending] = useState<PendingProposal | null>(pendingProposal)
  const [loadError, setLoadError] = useState(false)
  // DoR corrente: começa na prop (getIssue) quando ela vem; senão `null` até o self-fetch chegar.
  const [currentDor, setCurrentDor] = useState<Dor | null>(dor ?? null)
  // right-sizing (#455): a issue parece um ÉPICO? Só AVISA (sugere destrinchar) — nunca bloqueia.
  const [epicHint, setEpicHint] = useState(false)
  // auto-apply do DoR (#455): o sistema aplicou o DoR sozinho (autonomia free) → mostra "aprovado
  // automaticamente pelo sistema" (não um ✓ genérico que parece aprovação manual).
  const [autoApplied, setAutoApplied] = useState(false)
  // autonomia corrente: da prop se veio; senão self-fetch (getHealth) seedando aqui. Default 'free'
  // só afeta o passo de APLICAR em modo livre (D30) — nunca o gate de implementar.
  const [currentAutonomy, setCurrentAutonomy] = useState<AutonomyLevel | null>(autonomy ?? null)
  const confirmLabel = useRef<{
    title: string
    description: string
    confirm: string
    cancel: string
  } | null>(null)

  useEffect(() => {
    if (dor !== undefined) setCurrentDor(dor)
  }, [dor])
  useEffect(() => {
    if (autonomy !== undefined) setCurrentAutonomy(autonomy)
  }, [autonomy])
  useEffect(() => setPending(pendingProposal), [pendingProposal])

  // self-fetch (standalone): se o `dor` não veio por prop, busca a prontidão na montagem/troca de
  // número. Se o `autonomy` não veio, busca a régua via getHealth. No-op quando as props existem.
  useEffect(() => {
    if (dor !== undefined) return
    let alive = true
    setLoadError(false)
    getReadiness(number)
      .then((r) => {
        if (!alive) return
        setCurrentDor({ ready: r.ready, missing: r.missing })
        setEpicHint(!!r.epic_hint)
        setAutoApplied(!!r.auto_applied)
        if (r.has_pending_proposal && r.pending_execution_id != null) {
          getProposal(r.pending_execution_id)
            .then((p) => {
              if (alive && p.body && p.body.trim())
                setPending({ executionId: r.pending_execution_id as number, body: p.body })
            })
            .catch(() => {})
        }
      })
      .catch(() => {
        if (alive) setLoadError(true)
      })
    return () => {
      alive = false
    }
  }, [number, dor])

  useEffect(() => {
    if (autonomy !== undefined) return
    let alive = true
    getHealth()
      .then((h) => {
        if (alive) setCurrentAutonomy(((h.autonomy as AutonomyLevel) ?? 'free') || 'free')
      })
      .catch(() => {
        if (alive) setCurrentAutonomy('free')
      })
    return () => {
      alive = false
    }
  }, [autonomy])

  const state: FlowState = useMemo<FlowState>(() => {
    if (loadError) return 'erro_carga'
    if (action === 'impl') return 'implementando'
    if (action === 'refine' || refineRunId !== null) return 'refinando'
    if (pending !== null) return 'proposta_pendente'
    if (currentDor === null) return 'carregando'
    return currentDor.ready ? 'dor_aprovado' : 'dor_reprovado'
  }, [loadError, action, refineRunId, pending, currentDor])

  // re-check depois do refino: 1x via getReadiness (fallback getIssue já roda no pai via onRefreshIssue).
  // Procura uma proposta no run de refino que acabou; se houver, entra em proposta_pendente (mesmo que
  // o DoR ainda falte algo — deixa o humano aplicar o progresso parcial; ao aplicar, re-checa).
  async function recheckAfterRefine(runId: number) {
    let proposal: PendingProposal | null = null
    try {
      const p = await getProposal(runId)
      if (p.body && p.body.trim()) proposal = { executionId: runId, body: p.body }
    } catch {
      proposal = null // 404/erro ⇒ sem proposta aplicável
    }
    let readiness: Dor = currentDor ?? { ready: false, missing: [] }
    try {
      const r = await getReadiness(number)
      readiness = { ready: r.ready, missing: r.missing }
      setCurrentDor(readiness)
      if (!proposal && r.has_pending_proposal && r.pending_execution_id != null) {
        try {
          const p = await getProposal(r.pending_execution_id)
          if (p.body && p.body.trim())
            proposal = { executionId: r.pending_execution_id, body: p.body }
        } catch {
          /* ignora — cai no fallback abaixo */
        }
      }
    } catch {
      /* mantém o DoR corrente; o pai recarrega a issue em paralelo */
    }
    setRefineRunId(null)
    if (proposal) {
      setPending(proposal)
      if (currentAutonomy === 'free' && readiness.ready) {
        void autoApply(proposal, readiness)
        return
      }
      toast('Proposta pronta — revise e aplique.', 'success')
      return
    }
    // sem proposta aplicável → volta pro DoR com o que falta atualizado.
    if (!readiness.ready)
      toast('A issue ainda não está pronta — veja o que falta no DoR.', 'default')
    refreshIssue()
  }

  async function doRefine() {
    if (action || refineRunId !== null) return
    setAction('refine')
    try {
      const { run_id } = await dispatchEngineRefine(number)
      setRefineRunId(run_id)
      toast(`Refino disparado — execução #${run_id} ⚡`, 'success')
      dispatchRun(run_id)
      refreshIssue() // recarrega o feed contínuo NA HORA → o novo run entra na conversa já
      // o refino roda assíncrono; como o cockpit não recebe "done" aqui, re-checa uma vez já a
      // seguir (o motor pode já ter proposto em runs curtos) — caso contrário o humano re-abre.
      void recheckAfterRefine(run_id)
    } catch {
      setRefineRunId(null)
      toast('Erro ao disparar o motor (engine ligado?).', 'error')
    } finally {
      setAction(null)
    }
  }

  // aplica a proposta na issue (D30). `silent` = modo livre (sem confirm, com toast próprio).
  async function applyNow(p: PendingProposal, resultingDor: Dor, silent: boolean) {
    if (action) return
    setAction('apply')
    try {
      await applyProposal(p.executionId, p.body)
      setPending(null)
      setCurrentDor(resultingDor)
      toast(silent ? 'Proposta aplicada automaticamente (modo livre) ✓' : 'DoR aplicado na issue ✓', 'success')
      // re-check real pós-aplicação (o corpo mudou no GitHub).
      try {
        const r = await getReadiness(number)
        setCurrentDor({ ready: r.ready, missing: r.missing })
        if (r.ready) toast('Issue pronta — já pode implementar ▶', 'success')
      } catch {
        /* o pai recarrega a issue */
      }
      refreshIssue()
    } catch (e) {
      toast(e instanceof ApiError && e.detail ? e.detail : 'Não deu p/ aplicar — tente de novo.', 'error')
    } finally {
      setAction(null)
    }
  }

  function autoApply(p: PendingProposal, resultingDor: Dor) {
    return applyNow(p, resultingDor, true)
  }

  function askApply(p: PendingProposal) {
    confirmLabel.current = {
      title: `Aplicar a proposta na issue #${number}?`,
      description:
        'O corpo da issue no GitHub será substituído pela descrição acima. Essa é a versão que o motor vai implementar.',
      confirm: 'Aplicar na issue',
      cancel: 'Manter',
    }
    confirm.ask(() => void applyNow(p, currentDor ?? { ready: false, missing: [] }, false))
  }

  function askImplement() {
    confirmLabel.current = {
      title: `Implementar a issue #${number}?`,
      description:
        'O motor vai codar e abrir um PR com base nesta issue. O merge continua sendo seu.',
      confirm: 'Implementar',
      cancel: 'Agora não',
    }
    confirm.ask(() => void doImplement())
  }

  async function doImplement() {
    if (action) return
    setAction('impl')
    try {
      const { run_id } = await dispatchImplement(number)
      toast(`Implementação disparada — execução #${run_id} ▶`, 'success')
      dispatchRun(run_id)
      refreshIssue() // recarrega o feed contínuo NA HORA → o chip "Implementação" + o novo run
      // entram na conversa como registro da ação, sem esperar o poll nem refresh manual.
    } catch (e) {
      // 409 → motivo REAL do backend (DoR/impl ativa); volta pro estado reprovado p/ o humano agir.
      const msg =
        e instanceof ApiError && e.detail
          ? e.detail
          : 'A issue não está pronta (DoR) ou já há uma implementação ativa.'
      toast(msg, 'error')
      setCurrentDor({ ready: false, missing: currentDor?.missing ?? [] })
    } finally {
      setAction(null)
    }
  }

  const inFlight = action !== null || state === 'refinando' || state === 'implementando'
  const meta = STRIP[state]
  const cl = confirmLabel.current

  return (
    <Card className="bg-surface">
      <div role="status" aria-live="polite">
        <p className={`text-sm font-semibold ${meta.tone}`}>
          <span aria-hidden="true">{meta.icon}</span> {meta.label}
        </p>

        {/* auto-apply (#455): o SISTEMA aprovou/aplicou o DoR sozinho (autonomia free) — deixa claro
            que não foi aprovação manual sua. Só quando a issue está pronta (não vira ruído no reprovado). */}
        {autoApplied && state === 'dor_aprovado' && (
          <p
            data-testid="dor-auto-applied"
            className="mt-2 rounded-lg border border-success/40 bg-success/10 px-2.5 py-1.5 text-xs text-success"
          >
            🤖 DoR <b>aprovado e aplicado automaticamente pelo sistema</b> (autonomia free) — você não
            precisou aprovar à mão.
          </p>
        )}

        {/* right-sizing (#455): parece ÉPICO → sugere destrinchar. Só AVISA, não bloqueia o fluxo. */}
        {epicHint && (
          <p className="mt-2 rounded-lg border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-xs text-warning">
            🧩 Esta issue parece um <b>épico</b> (várias entregas). Considere <b>destrinchar</b> em
            issues-filhas em vez de refinar/implementar como uma só.
          </p>
        )}

        {/* checklist do que falta no DoR (não reescreve as strings do backend). */}
        {state === 'dor_reprovado' && currentDor && currentDor.missing.length > 0 && (
          <div className="mt-2">
            <CardLabel>Falta no DoR:</CardLabel>
            <ul role="list" className="space-y-0.5 text-xs text-muted">
              {currentDor!.missing.map((m) => (
                <li key={m}>
                  <span aria-hidden="true">☐ </span>
                  {capFirst(m)}
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* prévia read-only da nova descrição, DENTRO da tira, acima do Aplicar (proposta_pendente). */}
        {state === 'proposta_pendente' && pending && (
          <div className="mt-2">
            <CardLabel>Prévia da nova descrição (nada é escrito na issue sem o seu OK)</CardLabel>
            <div
              tabIndex={0}
              className="markdown-body max-h-72 overflow-auto rounded border border-accent/60 bg-background/40 p-3 text-sm"
            >
              <MarkdownView>{pending.body || '(sem corpo)'}</MarkdownView>
            </div>
          </div>
        )}
      </div>

      {/* ações CONTEXTUAIS: só os botões do estado atual (nunca os dois sempre-ligados). */}
      <div className="mt-3 flex flex-wrap gap-2">
        {state === 'carregando' && (
          <div className="h-11 w-40 animate-pulse rounded-lg bg-border/40" aria-hidden="true" />
        )}

        {state === 'erro_carga' && (
          <Button
            variant="default"
            onClick={() => {
              setLoadError(false)
              // standalone: re-dispara o self-fetch da prontidão (o efeito depende do loadError via
              // o guard; forçamos relendo aqui). Com props, o pai recarrega.
              if (dor === undefined) {
                getReadiness(number)
                  .then((r) => setCurrentDor({ ready: r.ready, missing: r.missing }))
                  .catch(() => setLoadError(true))
              } else {
                refreshIssue()
              }
            }}
          >
            Tentar de novo
          </Button>
        )}

        {state === 'dor_reprovado' && (
          <>
            <Button
              variant="default"
              disabled={inFlight}
              title="A issue precisa estar pronta (DoR) antes de implementar. O motor lê o repo e propõe o que falta."
              onClick={() => void doRefine()}
            >
              Refinar primeiro
            </Button>
            <Button variant="outline" disabled aria-disabled="true" title={IMPL_BLOCKED_TIP}>
              Implementar
            </Button>
          </>
        )}

        {state === 'refinando' && (
          <Button variant="default" disabled aria-disabled="true">
            Refino em andamento…
          </Button>
        )}

        {state === 'proposta_pendente' && pending && (
          <>
            <Button variant="default" disabled={inFlight} onClick={() => askApply(pending)}>
              Aplicar na issue
            </Button>
            <Button
              variant="outline"
              disabled={inFlight}
              onClick={() => {
                setPending(null)
                refreshIssue()
              }}
            >
              Descartar proposta
            </Button>
            <Button
              variant="outline"
              disabled
              aria-disabled="true"
              title="Aplique a proposta antes de implementar."
            >
              Implementar
            </Button>
          </>
        )}

        {state === 'dor_aprovado' && (
          <>
            <Button
              variant="default"
              disabled={inFlight}
              title="Coda e abre um PR. O merge é seu (gate humano)."
              onClick={askImplement}
            >
              Implementar
            </Button>
            <Button variant="outline" disabled={inFlight} onClick={() => void doRefine()}>
              Refinar de novo
            </Button>
          </>
        )}

        {state === 'implementando' && (
          <Button variant="default" disabled aria-disabled="true">
            Implementação em andamento…
          </Button>
        )}
      </div>

      {cl && (
        <ConfirmDialog
          open={confirm.open}
          onOpenChange={confirm.onOpenChange}
          title={cl.title}
          description={cl.description}
          confirmLabel={cl.confirm}
          cancelLabel={cl.cancel}
          destructive={false}
          onConfirm={confirm.confirm}
        />
      )}
    </Card>
  )
}
