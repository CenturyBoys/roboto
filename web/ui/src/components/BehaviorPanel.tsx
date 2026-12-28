import { AutonomyControl } from './AutonomyControl'
import { WipControl } from './WipControl'
import { EngineControl } from './EngineControl'
import { VscodeControl } from './VscodeControl'
import { IssueProviderControl } from './IssueProviderControl'
import { ForgeControl } from './ForgeControl'
import { SecretAllowlistControl } from './SecretAllowlistControl'
import { ReposControl } from './ReposControl'
import { IssueStatusMapEditor } from './IssueStatusMapEditor'
import { MinorsToggle } from './MinorsToggle'
import { AutoMergeToggle } from './AutoMergeToggle'
import { HygieneControl } from './HygieneControl'
import { UpdateControl } from './UpdateControl'

// Comportamento do agente (#468): os KNOBS de config que antes moravam (misturados) no Monitor —
// autonomia, motor, VS Code, origem da issue, forge, allowlist de segredo, repos, de→para de status,
// polir menores e auto-merge. Separados do Monitor p/ a tela LER como config, não como saúde. Cada
// card é o MESMO componente de antes (props/handlers intactos) — só mudou DE ONDE é montado.
// Capados a 75% da largura em telas grandes (leitura) e centralizados; full-width no mobile.
// HygieneControl (#472): limiares do agente de higiene (disco/cache/worktrees/intervalo).
export function BehaviorPanel() {
  return (
    <div
      className="mx-auto w-full space-y-4 lg:max-w-[75%]"
      data-testid="behavior-panel"
    >
      <AutonomyControl />
      <WipControl />
      <EngineControl />
      <VscodeControl />
      <IssueProviderControl />
      <ForgeControl />
      <SecretAllowlistControl />
      <ReposControl />
      <IssueStatusMapEditor />
      <MinorsToggle />
      <AutoMergeToggle />
      <HygieneControl />
      <UpdateControl />
    </div>
  )
}
