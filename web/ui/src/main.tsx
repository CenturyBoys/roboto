import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import './index.css'

// PWA: registra o service worker + AUTO-UPDATE. Quando um deploy novo troca o SW (versão hasheada
// no backend → skipWaiting/clients.claim), o `controllerchange` dispara e a aba RECARREGA sozinha
// p/ pegar a versão fresca — fim do "preso no carregando com shell velho". `hadController` evita
// recarregar na 1ª instalação; o guard `reloaded` evita loop.
if ('serviceWorker' in navigator) {
  const hadController = !!navigator.serviceWorker.controller
  let reloaded = false
  navigator.serviceWorker.register('/sw.js').catch(() => {})
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (hadController && !reloaded) {
      reloaded = true
      window.location.reload()
    }
  })
}

const root = document.getElementById('root')
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
}
