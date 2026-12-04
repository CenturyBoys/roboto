import { expect, test } from 'vitest'
import { render, screen } from '@testing-library/react'
import { Field } from './field'

test('liga o label ao controle e expõe o hint via aria-describedby', () => {
  render(
    <Field label="Nome" hint="seu nome">
      <input defaultValue="x" />
    </Field>,
  )
  const input = screen.getByLabelText('Nome') // só acha se htmlFor ↔ id bateram
  const describedBy = input.getAttribute('aria-describedby')
  expect(describedBy).toBeTruthy()
  expect(screen.getByText('seu nome').id).toBe(describedBy)
  expect(input).not.toHaveAttribute('aria-invalid')
})

test('erro substitui o hint, pinta destructive e marca aria-invalid', () => {
  render(
    <Field label="Email" hint="opcional" error="inválido">
      <input />
    </Field>,
  )
  const input = screen.getByLabelText('Email')
  expect(input).toHaveAttribute('aria-invalid', 'true')
  expect(screen.queryByText('opcional')).not.toBeInTheDocument() // hint some quando há erro
  const err = screen.getByText('inválido')
  expect(err).toHaveClass('text-destructive')
  expect(input.getAttribute('aria-describedby')).toBe(err.id)
})
