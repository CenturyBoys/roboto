import * as React from 'react'
import { cn } from '@/lib/utils'

// Input de texto padrão do cockpit. Centraliza o estilo que estava copiado em vários forms
// (ConnectDialog/Setup/ProvidersPanel). Sem anel de foco próprio aqui — o anel (--color-ring)
// entra na fatia de a11y dedicada, não como regra solta por componente.
export function Input({ className, ...props }: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        'w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm outline-none focus:border-accent disabled:opacity-50',
        className,
      )}
      {...props}
    />
  )
}
