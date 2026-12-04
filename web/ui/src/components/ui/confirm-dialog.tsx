import { useState } from 'react'
import { Dialog, DialogContent, DialogTitle, DialogDescription } from './dialog'
import { Button } from './button'

// Confirmação de ação DESTRUTIVA (a11y severidade alta): foco preso + Escape + botões nomeados pela
// AÇÃO ("Reverter PR" / "Manter"), nunca OK/Cancelar. `destructive` pinta o botão de confirmar.
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  cancelLabel = 'Manter',
  destructive = true,
  onConfirm,
}: {
  open: boolean
  onOpenChange: (o: boolean) => void
  title: string
  description?: React.ReactNode
  confirmLabel: string
  cancelLabel?: string
  destructive?: boolean
  onConfirm: () => void
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogTitle>{title}</DialogTitle>
        {description && <DialogDescription className="mt-2">{description}</DialogDescription>}
        <div className="mt-5 flex items-center justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            {cancelLabel}
          </Button>
          <Button
            variant={destructive ? 'outline' : 'default'}
            size="sm"
            className={destructive ? 'border-destructive/50 text-destructive hover:border-destructive' : undefined}
            onClick={() => {
              onConfirm()
              onOpenChange(false)
            }}
          >
            {confirmLabel}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}

// hook utilitário: estado de um confirm (qual ação está pendente de confirmação).
export function useConfirm() {
  const [pending, setPending] = useState<(() => void) | null>(null)
  return {
    open: pending !== null,
    ask: (fn: () => void) => setPending(() => fn),
    onOpenChange: (o: boolean) => {
      if (!o) setPending(null)
    },
    confirm: () => {
      pending?.()
      setPending(null)
    },
  }
}
