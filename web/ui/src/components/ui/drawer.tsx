import * as React from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { cn } from '@/lib/utils'
import { Icon } from './icon'

// Painel lateral (sheet) sobre o Radix Dialog: foco preso + Escape + foco de volta ao gatilho.
// Desliza pela direita no desktop; vira bottom-sheet no mobile. Usado p/ "Detalhes" da execução
// (metadados secundários) — chat-first: o conteúdo principal é a Thread, isto fica sob 1 clique.
export const Drawer = DialogPrimitive.Root
export const DrawerTrigger = DialogPrimitive.Trigger
export const DrawerClose = DialogPrimitive.Close

export function DrawerContent({
  className,
  children,
  title,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & { title: React.ReactNode }) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/50" />
      <DialogPrimitive.Content
        className={cn(
          'fixed z-50 flex flex-col gap-3 border-border bg-surface shadow-xl outline-none',
          // mobile: bottom-sheet · desktop: painel à direita
          'inset-x-0 bottom-0 max-h-[85vh] rounded-t-2xl border-t p-4',
          'sm:inset-y-0 sm:left-auto sm:right-0 sm:bottom-auto sm:max-h-none sm:w-[360px] sm:rounded-none sm:border-l sm:p-4',
          className,
        )}
        {...props}
      >
        <div className="flex items-center justify-between">
          <DialogPrimitive.Title className="text-sm font-semibold">{title}</DialogPrimitive.Title>
          <DialogPrimitive.Close aria-label="fechar" className="rounded p-1 text-muted hover:text-foreground">
            <Icon name="close" className="h-4 w-4" />
          </DialogPrimitive.Close>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  )
}
