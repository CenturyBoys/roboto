import { useState } from 'react'
import { cn } from '@/lib/utils'

// Logo de marca servido por CDN (não self-hosted). Trade-off aceito a pedido: offline/PWA sem rede
// NÃO renderiza a imagem — cai no fallback (inicial do rótulo), e o `alt` cobre leitores de tela.
// `invert` serve logos monocromáticos pretos (ex.: OpenAI) que ficariam invisíveis no tema escuro:
// filter: invert(1) → vira branco. onError esconde a img quebrada e mostra a inicial (layout estável).
export function BrandLogo({
  src,
  label,
  invert = false,
  className,
}: {
  src: string
  label: string
  invert?: boolean
  className?: string
}) {
  const [failed, setFailed] = useState(false)
  if (failed) {
    // fallback neutro: inicial do rótulo num quadrado do mesmo footprint (não quebra o grid)
    return (
      <span
        aria-hidden
        className={cn('inline-grid place-items-center rounded font-semibold text-muted', className)}
      >
        {label.charAt(0).toUpperCase()}
      </span>
    )
  }
  return (
    <img
      src={src}
      alt={label}
      loading="lazy"
      onError={() => setFailed(true)}
      className={cn('object-contain', className)}
      style={invert ? { filter: 'invert(1)' } : undefined}
    />
  )
}
