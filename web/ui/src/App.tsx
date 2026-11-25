import { ToastProvider } from '@/components/ui/toast'
import { AppShell } from '@/components/shell/AppShell'

// A casca da torre de controle vive em AppShell (sidebar de agentes + nav + views). O App só provê
// o contexto de toast. Todo o estado/layout migrou pro AppShell neste incremento.
export default function App() {
  return (
    <ToastProvider>
      <AppShell />
    </ToastProvider>
  )
}
