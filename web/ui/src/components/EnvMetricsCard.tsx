import { useCallback, useEffect, useState } from 'react'
import { getEnv } from '@/lib/api'
import type { DockerMetrics, EnvMetrics, LastGc } from '@/types'
import { Card } from './ui/card'
import { Icon } from './ui/icon'

// Ambiente (#467/#468): saúde da MÁQUINA num golpe — disco, CPU, memória e uso do docker. Pedido do
// dono: o disco encheu a 92% e matou a CI sem aviso; aqui a barra de disco vira ÂMBAR (≥80%) e
// VERMELHA (≥90%) p/ VER o limite chegando. Determinístico (sem LLM); sonda a cada 8s (read-only,
// barato). Cada bloco degrada p/ "sem dado" quando o backend não conseguiu ler (ex.: docker ausente).

const WARN_PCT = 80
const DANGER_PCT = 90

function barColor(percent: number): string {
  if (percent >= DANGER_PCT) return 'bg-destructive'
  if (percent >= WARN_PCT) return 'bg-warning'
  return 'bg-success'
}

// Cue NÃO-cromático (WCAG: nunca informar só por cor): além da barra âmbar/vermelha, um RÓTULO de
// texto diz o estado — um usuário com daltonismo vê "atenção"/"crítico", não só a cor.
function statusLabel(percent: number): { text: string; className: string } | null {
  if (percent >= DANGER_PCT) return { text: 'crítico', className: 'text-destructive' }
  if (percent >= WARN_PCT) return { text: 'atenção', className: 'text-warning' }
  return null
}

function UsageBar({
  icon,
  label,
  percent,
  detail,
}: {
  icon: 'disk' | 'cpu' | 'memory'
  label: string
  percent: number | null
  detail: string
}) {
  const known = percent != null
  const status = known ? statusLabel(percent) : null
  return (
    <div data-testid={`env-${icon}`}>
      <div className="mb-1 flex items-center justify-between gap-2 text-sm">
        <span className="flex items-center gap-1.5 font-medium">
          <Icon name={icon} className="h-4 w-4 text-muted" /> {label}
          {status && (
            <span className={`text-xs font-semibold uppercase ${status.className}`}>
              · {status.text}
            </span>
          )}
        </span>
        <span className="font-mono text-muted">
          {known ? `${detail} · ${percent.toFixed(0)}%` : 'sem dado'}
        </span>
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-border">
        {known && (
          <div
            className={`h-full ${barColor(percent)}`}
            role="meter"
            aria-label={label}
            aria-valuenow={Math.round(percent)}
            aria-valuemin={0}
            aria-valuemax={100}
            style={{ width: `${Math.min(Math.max(percent, 0), 100)}%` }}
          />
        )}
      </div>
    </div>
  )
}

function gb(value: number | null): string {
  return value == null ? '—' : `${value.toFixed(1)} GB`
}

function DockerUsage({ docker }: { docker: DockerMetrics }) {
  const linhas: Array<[string, number | null]> = [
    ['Build cache', docker.build_cache_gb],
    ['Volumes', docker.volumes_gb],
    ['Imagens', docker.images_gb],
    ['Recuperável', docker.reclaimable_gb],
  ]
  const semDocker = linhas.every(([, v]) => v == null)
  return (
    <div data-testid="env-docker">
      <div className="mb-1 flex items-center gap-1.5 text-sm font-medium">
        <Icon name="docker" className="h-4 w-4 text-muted" /> Docker
      </div>
      {semDocker ? (
        <p className="text-xs text-muted">docker indisponível neste host</p>
      ) : (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
          {linhas.map(([rotulo, valor]) => (
            <div key={rotulo} className="flex items-center justify-between">
              <dt className="text-muted">{rotulo}</dt>
              <dd className="font-mono tabular-nums">{gb(valor)}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
}

// "há X" humano e curto a partir de um ISO 8601 (contexto de monitoramento, não precisão de relógio).
function haQuanto(iso: string): string {
  const quando = Date.parse(iso)
  if (Number.isNaN(quando)) return ''
  const segs = Math.max(0, Math.round((Date.now() - quando) / 1000))
  if (segs < 60) return 'agora há pouco'
  const mins = Math.round(segs / 60)
  if (mins < 60) return `há ${mins} min`
  const horas = Math.round(mins / 60)
  if (horas < 24) return `há ${horas} h`
  return `há ${Math.round(horas / 24)} d`
}

// Última limpeza do agente de higiene (#472): linha DISCRETA (contexto de monitoramento). "nunca"
// quando o fleet ainda não precisou limpar; senão "há 12 min · liberou 3.4 GB".
function LastGcLine({ lastGc }: { lastGc: LastGc | null }) {
  const texto = lastGc
    ? `${haQuanto(lastGc.at)} · liberou ${lastGc.freed_gb.toFixed(1)} GB`
    : 'nunca'
  return (
    <div
      data-testid="env-last-gc"
      className="flex items-center gap-1.5 border-t border-border pt-3 text-xs text-muted"
      title={lastGc?.summary ?? 'O agente de higiene ainda não precisou limpar o ambiente.'}
    >
      <span aria-hidden>🧹</span> Última limpeza: {texto}
    </div>
  )
}

export function EnvMetricsCard() {
  const [env, setEnv] = useState<EnvMetrics | null>(null)
  const [error, setError] = useState(false)

  const load = useCallback(() => {
    getEnv()
      .then((e) => {
        setEnv(e)
        setError(false)
      })
      .catch(() => setError(true))
  }, [])

  useEffect(() => {
    load()
    const timer = setInterval(load, 8000) // read-only e barato → sonda a máquina viva
    return () => clearInterval(timer)
  }, [load])

  return (
    <Card data-testid="env-metrics">
      <div className="mb-3 flex items-center justify-between">
        <span className="font-bold">Ambiente</span>
        <span className="text-xs text-muted">disco · CPU · memória · docker</span>
      </div>
      {error && !env ? (
        <p className="text-sm text-muted">Não consegui ler as métricas de ambiente.</p>
      ) : !env ? (
        <p className="text-sm text-muted">Carregando…</p>
      ) : (
        <div className="space-y-3">
          <UsageBar
            icon="disk"
            label="Disco"
            percent={env.disk?.percent ?? null}
            detail={env.disk ? `${gb(env.disk.free_gb)} livre de ${gb(env.disk.total_gb)}` : ''}
          />
          <UsageBar
            icon="cpu"
            label="CPU"
            percent={env.cpu.percent}
            detail={env.cpu.cores != null ? `${env.cpu.cores} núcleos` : ''}
          />
          <UsageBar
            icon="memory"
            label="Memória"
            percent={env.memory.percent}
            detail={env.memory.total_gb != null ? `${gb(env.memory.total_gb)} total` : ''}
          />
          <div className="border-t border-border pt-3">
            <DockerUsage docker={env.docker} />
          </div>
          <LastGcLine lastGc={env.last_gc} />
        </div>
      )}
    </Card>
  )
}
