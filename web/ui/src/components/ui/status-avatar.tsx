import { cn } from '@/lib/utils'

// AVATAR DE STATUS (ideia do dono): o "pontinho" azul/vermelho de status vira um AVATAR pixel-art do
// Potter — um token tipo "dado" com o raio ⚡ vazado — TINGIDO pela cor do status atual. A silhueta é
// desenhada em `currentColor` (o raio é um furo via fill-rule evenodd), então basta trocar a cor do
// texto p/ "passar a máscara" de cada estado. Cara de app de mensagem (cada conversa tem seu avatar),
// e o status continua legível (a palavra do estado vive ao lado — cor nunca é o único sinal).
//
// O desenho é propositalmente simples/geométrico (token + raio pixelado); dá p/ trocar por um pixel
// art mais fino depois sem mexer em quem usa — só este arquivo.

// estado da fase → classe de cor (mesma régua dos dots antigos). `live` tem precedência (verde).
function statusColor(state: string, live: boolean): string {
  if (live) return 'text-success'
  if (state === 'done') return 'text-success'
  if (state === 'failed' || state === 'abandoned') return 'text-destructive'
  if (state === 'running' || state === 'verifying') return 'text-info'
  if (state === 'waiting' || state === 'queued') return 'text-warning'
  return 'text-muted'
}

// token "dado" com o raio ⚡ VAZADO (fill-rule evenodd: o retângulo arredondado é a massa, o raio é o
// buraco por onde aparece o fundo). Tudo em currentColor → o pai decide a cor (o status).
function PotterGlyph() {
  return (
    <svg viewBox="0 0 16 16" fill="currentColor" className="size-full" aria-hidden>
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M3 1h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V3a2 2 0 0 1 2-2Zm6.1 2.2L4.9 9h2.5l-.7 3.9L11.2 7H8.6l.5-3.8Z"
      />
    </svg>
  )
}

export function StatusAvatar({
  state = '',
  live = false,
  epic = false,
  label,
  className,
}: {
  state?: string
  live?: boolean
  epic?: boolean // épico usa a cor de destaque (accent), não a régua de status
  label?: string // texto p/ leitores de tela / tooltip (o status por extenso)
  className?: string // tamanho via caller (ex.: 'size-5'); twMerge resolve conflito
}) {
  const color = epic ? 'text-accent' : statusColor(state, live)
  return (
    <span
      className={cn('inline-grid size-5 shrink-0 place-items-center', color, className)}
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      title={label}
    >
      <PotterGlyph />
    </span>
  )
}
