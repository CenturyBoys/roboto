import * as React from 'react'
import { cn } from '@/lib/utils'

// Campo de formulário: label + controle + hint/erro, com a11y ligada (htmlFor + aria-describedby +
// aria-invalid). Liga o id no ÚNICO controle filho automaticamente (clona) — o caller só passa o
// input. `error` substitui o `hint` e pinta em `destructive`. Tokens only (nada de cor crua).
export function Field({
  label,
  hint,
  error,
  required,
  className,
  children,
}: {
  label?: React.ReactNode
  hint?: React.ReactNode
  error?: React.ReactNode
  required?: boolean
  className?: string
  children: React.ReactElement
}) {
  const autoId = React.useId()
  const childProps = children.props as { id?: string }
  const id = childProps.id ?? autoId
  const hintId = hint && !error ? `${id}-hint` : undefined
  const errId = error ? `${id}-err` : undefined
  const describedBy = errId ?? hintId

  const control = React.cloneElement(children as React.ReactElement<Record<string, unknown>>, {
    id,
    'aria-describedby': describedBy,
    'aria-invalid': error ? true : undefined,
  })

  return (
    <div className={cn('flex flex-col gap-1', className)}>
      {label && (
        <label htmlFor={id} className="text-xs text-muted">
          {label}
          {required && <span className="text-accent"> *</span>}
        </label>
      )}
      {control}
      {hint && !error && (
        <p id={hintId} className="text-[11px] text-muted">
          {hint}
        </p>
      )}
      {error && (
        <p id={errId} className="text-[11px] text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}
