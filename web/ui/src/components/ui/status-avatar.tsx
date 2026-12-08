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

// token "dado" (quadrado arredondado) com o raio ⚡ VAZADO (fill-rule evenodd: o quadrado é a massa, o
// raio é o buraco por onde aparece o fundo). viewBox 24 + raio bem-proporcionado (estilo do ícone de
// zap) → lê limpo a 20–24px. Tudo em currentColor: o pai decide a cor (o status).
function PotterGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className="size-full" aria-hidden>
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M5 2h14a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H5a3 3 0 0 1-3-3V5a3 3 0 0 1 3-3Zm8.4 3.1a.5.5 0 0 0-.9-.3L7.2 11.5a.6.6 0 0 0 .47.98h3.11l-.78 5.42a.5.5 0 0 0 .9.36l5.3-6.74a.6.6 0 0 0-.47-.97h-3.14l.8-5.45Z"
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
