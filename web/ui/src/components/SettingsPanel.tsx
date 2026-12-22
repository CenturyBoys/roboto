import { useState } from 'react'
import { FleetMonitor } from './FleetMonitor'
import { Costs } from './Costs'
import { BehaviorPanel } from './BehaviorPanel'
import { ProvidersPanel } from './ProvidersPanel'
import { Tabs, TabsList, TabsTrigger, TabsContent } from './ui/tabs'
import { Icon } from './ui/icon'

// Configuração/gestão num item só — TRÊS abas CLARAS (#468):
//   • Monitor: SÓ monitoramento — saúde da frota (runs/dead-letters/orçamento) + Ambiente (disco/
//     CPU/memória + docker, #467) + custos (gasto/tokens). Nada de config aqui.
//   • Comportamento do agente: os KNOBS de config (autonomia/motor/forge/repos/issue-provider/…) que
//     antes estavam MISTURADOS no monitor. Agora separados → a tela lê como config, não como saúde.
//   • Contas & Modelos: provedores (ProvidersPanel) — intacto.
// Reorg de #468: o Monitor virou monitoramento de verdade; a config saiu p/ "Comportamento". A aba
// ativa persiste; deep-link via initialTab. (compat: valores antigos 'costs'/'accounts' no storage
// mapeiam p/ 'monitor'/'accounts'.)

type Tab = 'monitor' | 'behavior' | 'accounts'

function normalizeTab(raw: string | null, fallback: Tab): Tab {
  if (raw === 'monitor' || raw === 'behavior' || raw === 'accounts') return raw
  if (raw === 'costs') return 'monitor' // custos virou seção do Monitor (#468)
  return fallback
}

export function SettingsPanel({ initialTab = 'monitor' }: { initialTab?: Tab }) {
  const [tab, setTab] = useState<Tab>(() =>
    normalizeTab(localStorage.getItem('settings.tab'), initialTab),
  )
  function pick(value: string) {
    const next = normalizeTab(value, 'monitor')
    setTab(next)
    localStorage.setItem('settings.tab', next)
  }

  return (
    <Tabs value={tab} onValueChange={pick} className="space-y-3">
      <TabsList aria-label="Configuração">
        <TabsTrigger value="monitor">
          <Icon name="monitor" className="h-4 w-4" /> Monitor
        </TabsTrigger>
        <TabsTrigger value="behavior">
          <Icon name="sliders" className="h-4 w-4" /> Comportamento do agente
        </TabsTrigger>
        <TabsTrigger value="accounts">
          <Icon name="gear" className="h-4 w-4" /> Contas &amp; Modelos
        </TabsTrigger>
      </TabsList>
      <TabsContent value="monitor">
        <div className="space-y-4">
          <FleetMonitor />
          <Costs />
        </div>
      </TabsContent>
      <TabsContent value="behavior">
        <BehaviorPanel />
      </TabsContent>
      <TabsContent value="accounts">
        <ProvidersPanel />
      </TabsContent>
    </Tabs>
  )
}
