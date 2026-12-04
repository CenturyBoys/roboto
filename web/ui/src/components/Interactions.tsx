import { useCallback, useEffect, useState } from 'react'
import { answerInteraction, listInteractions } from '@/lib/api'
import type { Interaction } from '@/types'
import { ApprovalCard } from './ApprovalCard'

// Inbox de HITL (Fatia 3): responder as pendências do motor pelo cockpit. Reusa o ApprovalCard (a
// mesma peça do fio da conversa) — aqui sem `risk` (não há ExecutionDetail), então o card cai no
// fallback de risco por palavra. Mesmo backend do reply do Telegram (1ª válida vence).
export function Interactions() {
  const [rows, setRows] = useState<Interaction[]>([])
  const [error, setError] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState<number | null>(null)

  const load = useCallback(async () => {
    try {
      setRows((await listInteractions()).interactions)
      setError(null)
    } catch {
      setError('erro ao carregar (token correto?)')
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  async function answer(id: number, text: string) {
    if (!text.trim()) return
    setBusy(id)
    try {
      await answerInteraction(id, text)
      await load()
    } catch {
      setError('erro ao responder')
    } finally {
      setBusy(null)
    }
  }

  if (error) return <p className="text-muted">{error}</p>
  if (!rows.length) return <p className="text-muted">nenhuma interação pendente 🎉</p>
  return (
    <div className="flex flex-col gap-3">
      {rows.map((i) => (
        <ApprovalCard
          key={i.id}
          interaction={i}
          busy={busy === i.id}
          reason={drafts[i.id] ?? ''}
          onReason={(v) => setDrafts((d) => ({ ...d, [i.id]: v }))}
          onDecide={(ans) => void answer(i.id, ans)}
        />
      ))}
    </div>
  )
}
