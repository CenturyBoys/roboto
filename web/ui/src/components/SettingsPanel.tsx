import { useState } from 'react'
import { FleetMonitor } from './FleetMonitor'
import { Costs } from './Costs'
import { ProvidersPanel } from './ProvidersPanel'
import { Tabs, TabsList, TabsTrigger, TabsContent } from './ui/tabs'
import { Icon } from './ui/icon'

// Configuração/gestão num item só (três abas): Monitor (saúde + knobs de autonomia/flags), Custos
// (gasto) e Contas e modelos (provedores). Tira do nav três itens que eram "gestão", não fluxo
// operacional (Execuções/Inbox/Mapa). Aba ativa persiste; deep-link via initialTab.

type Tab = 'monitor' | 'costs' | 'accounts'

export function SettingsPanel({ initialTab = 'monitor' }: { initialTab?: Tab }) {
  const [tab, setTab] = useState<Tab>(() => {
    const saved = localStorage.getItem('settings.tab')
    return saved === 'monitor' || saved === 'costs' || saved === 'accounts' ? saved : initialTab
  })
  function pick(t: string) {
    const v = t === 'costs' ? 'costs' : t === 'accounts' ? 'accounts' : 'monitor'
    setTab(v)
    localStorage.setItem('settings.tab', v)
  }

  return (
    <Tabs value={tab} onValueChange={pick} className="space-y-3">
      <TabsList aria-label="Configuração">
        <TabsTrigger value="monitor">
          <Icon name="monitor" className="h-4 w-4" /> Monitor
        </TabsTrigger>
        <TabsTrigger value="costs">
          <Icon name="cost" className="h-4 w-4" /> Custos
        </TabsTrigger>
        <TabsTrigger value="accounts">
          <Icon name="gear" className="h-4 w-4" /> Contas e modelos
        </TabsTrigger>
      </TabsList>
      <TabsContent value="monitor">
        <FleetMonitor />
      </TabsContent>
      <TabsContent value="costs">
        <Costs />
      </TabsContent>
      <TabsContent value="accounts">
        <ProvidersPanel />
      </TabsContent>
    </Tabs>
  )
}
