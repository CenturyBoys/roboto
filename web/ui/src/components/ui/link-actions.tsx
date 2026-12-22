import { useState } from 'react'

// Ações padrão p/ um link de login (OAuth etc.): "Copiar link" + "Abrir link". Padrão único em TODO
// fluxo de login-com-link — NÃO abrir sozinho (o auto-open vai pro navegador DEFAULT, ex.: Firefox,
// quando o usuário quer colar no Chrome). Copiar deixa ele colar onde quiser; Abrir é opcional.
export function LinkActions({ url, className = '' }: { url: string; className?: string }) {
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard?.writeText(url)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      setCopied(false)
    }
  }

  return (
    <div className={'flex flex-wrap items-center gap-2 ' + className}>
      <button
        type="button"
        onClick={() => void copy()}
        className="rounded bg-accent/15 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/25"
      >
        {copied ? 'link copiado ✓' : 'Copiar link'}
      </button>
      <a
        href={url}
        target="_blank"
        rel="noreferrer"
        className="rounded border border-border px-2 py-1 text-xs font-medium text-accent hover:border-accent"
      >
        Abrir link ↗
      </a>
    </div>
  )
}
