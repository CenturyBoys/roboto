import { expect, test } from 'vitest'
import { render } from '@testing-library/react'
import { StatusAvatar } from './status-avatar'

// o avatar é tingido pela COR do status (currentColor via classe text-*) — "a máscara de cada status".
test('tinge pela cor do status (running=info, failed=destructive, done=success)', () => {
  const { container, rerender } = render(<StatusAvatar state="running" label="rodando" />)
  const el = container.firstChild as HTMLElement
  expect(el.className).toContain('text-info')
  expect(el).toHaveAttribute('aria-label', 'rodando') // status também por TEXTO (não só cor)
  rerender(<StatusAvatar state="failed" />)
  expect((container.firstChild as HTMLElement).className).toContain('text-destructive')
  rerender(<StatusAvatar state="done" />)
  expect((container.firstChild as HTMLElement).className).toContain('text-success')
})

test('live tem precedência (verde) e épico usa accent', () => {
  const { container, rerender } = render(<StatusAvatar state="queued" live />)
  expect((container.firstChild as HTMLElement).className).toContain('text-success')
  rerender(<StatusAvatar state="running" epic />)
  expect((container.firstChild as HTMLElement).className).toContain('text-accent')
})
