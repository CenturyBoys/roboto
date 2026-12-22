import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { EnvMetricsCard } from './EnvMetricsCard'
import type { EnvMetrics } from '@/types'

function stub(env: EnvMetrics) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      new Response(JSON.stringify(env), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }),
    ),
  )
}

beforeEach(() => localStorage.setItem('rtok', 't'))
afterEach(() => vi.unstubAllGlobals())

const full: EnvMetrics = {
  disk: { total_gb: 100, used_gb: 50, free_gb: 50, percent: 50 },
  cpu: { percent: 25, cores: 8, load1: 2 },
  memory: { total_gb: 16, used_gb: 8, percent: 50 },
  docker: { images_gb: 2.5, build_cache_gb: 3, volumes_gb: 0.5, reclaimable_gb: 4 },
  last_gc: null,
}

test('mostra disco/CPU/memória e uso do docker', async () => {
  stub(full)
  render(<EnvMetricsCard />)
  const disco = await screen.findByTestId('env-disk')
  expect(within(disco).getByText(/50.0 GB livre de 100.0 GB · 50%/)).toBeInTheDocument()
  expect(within(screen.getByTestId('env-cpu')).getByText(/8 núcleos · 25%/)).toBeInTheDocument()
  const docker = screen.getByTestId('env-docker')
  expect(within(docker).getByText('Build cache')).toBeInTheDocument()
  expect(within(docker).getByText('3.0 GB')).toBeInTheDocument()
})

test('barra de disco fica âmbar em ≥80% e vermelha em ≥90%', async () => {
  stub({ ...full, disk: { total_gb: 100, used_gb: 85, free_gb: 15, percent: 85 } })
  const { unmount } = render(<EnvMetricsCard />)
  const discoAmbar = await screen.findByTestId('env-disk')
  expect(within(discoAmbar).getByRole('meter').className).toContain('bg-warning')
  // cue NÃO-cromático (WCAG): texto além da cor
  expect(within(discoAmbar).getByText(/atenção/)).toBeInTheDocument()
  unmount()

  stub({ ...full, disk: { total_gb: 100, used_gb: 92, free_gb: 8, percent: 92 } })
  render(<EnvMetricsCard />)
  await waitFor(() => {
    const disco = screen.getByTestId('env-disk')
    expect(within(disco).getByRole('meter').className).toContain('bg-destructive')
    expect(within(disco).getByText(/crítico/)).toBeInTheDocument()
  })
})

test('degrada quando docker está ausente (nulls)', async () => {
  stub({
    ...full,
    docker: { images_gb: null, build_cache_gb: null, volumes_gb: null, reclaimable_gb: null },
  })
  render(<EnvMetricsCard />)
  const docker = await screen.findByTestId('env-docker')
  expect(within(docker).getByText(/docker indisponível/)).toBeInTheDocument()
})

test('mostra "sem dado" quando CPU/memória vêm null', async () => {
  stub({
    disk: full.disk,
    cpu: { percent: null, cores: null, load1: null },
    memory: { total_gb: null, used_gb: null, percent: null },
    docker: full.docker,
    last_gc: null,
  })
  render(<EnvMetricsCard />)
  const cpu = await screen.findByTestId('env-cpu')
  expect(within(cpu).getByText('sem dado')).toBeInTheDocument()
})

test('mostra a última limpeza do agente de higiene (#472)', async () => {
  const at = new Date(Date.now() - 12 * 60 * 1000).toISOString() // há 12 min
  stub({ ...full, last_gc: { at, freed_gb: 3.4, summary: 'disco a 90% ≥ 85% · docker: 2 itens' } })
  render(<EnvMetricsCard />)
  const linha = await screen.findByTestId('env-last-gc')
  expect(within(linha).getByText(/Última limpeza: há 12 min · liberou 3.4 GB/)).toBeInTheDocument()
})

test('última limpeza mostra "nunca" quando last_gc é null', async () => {
  stub({ ...full, last_gc: null })
  render(<EnvMetricsCard />)
  const linha = await screen.findByTestId('env-last-gc')
  expect(within(linha).getByText(/Última limpeza: nunca/)).toBeInTheDocument()
})
