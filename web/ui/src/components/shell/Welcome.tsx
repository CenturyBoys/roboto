// Home / estado-vazio da área principal (#389): ao abrir o cockpit (nada selecionado), mostra uma
// tela de boas-vindas LIMPA (logo + nome em cinza, como o splash de boot) em vez de abrir a Frota
// sozinho — o usuário escolhe no menu o que ver (conversa, Mapa, Visão geral). Cara de app de chat
// sem conversa aberta. Uma dica discreta embaixo orienta o 1º passo.
export function Welcome() {
  return (
    <div
      data-testid="welcome-home"
      className="flex h-full flex-col items-center justify-center gap-3 text-center"
    >
      <div className="grid h-14 w-14 place-items-center rounded-2xl border border-border text-3xl text-muted">
        ⚡
      </div>
      <span className="text-xl font-semibold tracking-wide text-muted">Potter</span>
      <p className="max-w-xs text-sm text-muted/80">
        Selecione uma <span className="text-foreground/70">conversa</span> no menu à esquerda — ou
        abra o <span className="text-foreground/70">Mapa</span> / a{' '}
        <span className="text-foreground/70">Visão geral da frota</span>.
      </p>
    </div>
  )
}
