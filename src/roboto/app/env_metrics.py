"""Snapshot DETERMINÍSTICO de saúde do ambiente (disco/CPU/memória + uso do docker).

Pedido do dono: o disco da frota encheu (92%) e matou a CI ("No space left on device"); hoje NÃO há
visibilidade da saúde da máquina. Este módulo coleta um retrato barato e read-only — SEM LLM — p/ o
cockpit ver a máquina chegando no limite ANTES de estourar.

Determinismo-primeiro e sem dependência nova: disco via `shutil.disk_usage` (stdlib); CPU/memória
via `/proc` (Linux) + `os` (load/cores); uso do docker via `docker system df --format '{{json .}}'`
(espelha `service_provision._docker`). TODO leitor é INJETÁVEL → testável sem I/O real.

Degrada com elegância: qualquer leitor que falhe vira `None` naquele bloco (nunca derruba a rota).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass

_GiB = 1024**3  # bytes por GiB (disco/memória em base 2, como `free`/`df -h`)

# Leitores INJETÁVEIS (p/ teste sem tocar o SO/docker):
DiskUsageReader = Callable[[str], tuple[int, int, int]]  # (total, used, free) em bytes
ProcReader = Callable[[str], str]  # caminho de /proc → conteúdo
LoadReader = Callable[[], tuple[float, float, float]]  # os.getloadavg()
CoresReader = Callable[[], int | None]  # os.cpu_count()
DockerDf = Callable[[], tuple[int, str]]  # (rc, stdout) de `docker system df`


@dataclass(frozen=True)
class DiskMetrics:
    total_gb: float
    used_gb: float
    free_gb: float
    percent: float  # 0..100 (usado/total)


@dataclass(frozen=True)
class CpuMetrics:
    percent: float | None  # carga de 1min ÷ cores × 100 (aproximação barata, sem amostrar)
    cores: int | None
    load1: float | None


@dataclass(frozen=True)
class MemoryMetrics:
    total_gb: float | None
    used_gb: float | None
    percent: float | None  # 0..100


@dataclass(frozen=True)
class DockerMetrics:
    images_gb: float | None
    build_cache_gb: float | None
    volumes_gb: float | None
    reclaimable_gb: float | None  # total recuperável (`docker system prune`) somado dos tipos


@dataclass(frozen=True)
class EnvSnapshot:
    disk: DiskMetrics | None
    cpu: CpuMetrics
    memory: MemoryMetrics
    docker: DockerMetrics

    def to_dict(self) -> dict[str, object]:
        return {
            "disk": asdict(self.disk) if self.disk is not None else None,
            "cpu": asdict(self.cpu),
            "memory": asdict(self.memory),
            "docker": asdict(self.docker),
        }


def _gb(num_bytes: float) -> float:
    return round(num_bytes / _GiB, 2)


def read_disk(path: str = "/", *, reader: DiskUsageReader | None = None) -> DiskMetrics | None:
    """Disco da raiz via `shutil.disk_usage` (stdlib). None se o SO recusar (nunca propaga)."""
    usage = reader or shutil.disk_usage
    try:
        total, used, free = usage(path)
    except OSError:
        return None
    percent = round(used / total * 100, 1) if total > 0 else 0.0
    return DiskMetrics(total_gb=_gb(total), used_gb=_gb(used), free_gb=_gb(free), percent=percent)


def _read_proc(path: str) -> str:
    with open(path, encoding="utf-8") as handle:  # noqa: PTH123 — /proc não é path de projeto
        return handle.read()


def read_cpu(
    *, load: LoadReader | None = None, cores: CoresReader | None = None
) -> CpuMetrics:
    """CPU via load-average de 1min ÷ núcleos (aproximação barata, SEM amostrar — determinístico e
    não-bloqueante). Cada leitor degrada pra None por conta própria."""
    getloadavg = load or os.getloadavg
    cpu_count = cores or os.cpu_count

    cores_n: int | None
    try:
        cores_n = cpu_count()
    except OSError:
        cores_n = None

    load1: float | None
    try:
        load1 = round(getloadavg()[0], 2)
    except OSError:
        load1 = None

    percent: float | None = None
    if load1 is not None and cores_n:
        percent = round(min(load1 / cores_n * 100, 100.0), 1)
    return CpuMetrics(percent=percent, cores=cores_n, load1=load1)


def parse_meminfo(text: str) -> MemoryMetrics:
    """Parseia /proc/meminfo (kB → GiB). Usado = Total − Available (como `free` reporta o 'usado'
    real, descontando cache reutilizável). Campos faltando → None."""
    kb: dict[str, int] = {}
    for linha in text.splitlines():
        campo, _, resto = linha.partition(":")
        valor = resto.strip().split()
        if valor and valor[0].isdigit():
            kb[campo.strip()] = int(valor[0])
    total_kb = kb.get("MemTotal")
    available_kb = kb.get("MemAvailable")
    if total_kb is None:
        return MemoryMetrics(total_gb=None, used_gb=None, percent=None)
    total_gb = _gb(total_kb * 1024)
    if available_kb is None:
        return MemoryMetrics(total_gb=total_gb, used_gb=None, percent=None)
    used_kb = max(total_kb - available_kb, 0)
    percent = round(used_kb / total_kb * 100, 1) if total_kb > 0 else 0.0
    return MemoryMetrics(total_gb=total_gb, used_gb=_gb(used_kb * 1024), percent=percent)


def read_memory(*, reader: ProcReader | None = None) -> MemoryMetrics:
    read = reader or _read_proc
    try:
        return parse_meminfo(read("/proc/meminfo"))
    except OSError:
        return MemoryMetrics(total_gb=None, used_gb=None, percent=None)


def _docker_df() -> tuple[int, str]:
    """`docker system df` em JSON-por-linha (espelha service_provision._docker). Degrada (rc!=0) sem
    docker — nunca crasha."""
    try:
        proc = subprocess.run(  # noqa: S603,S607 — args fixos do harness, não input do modelo
            ["docker", "system", "df", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 127, ""
    return proc.returncode, proc.stdout or ""


def _size_to_gb(raw: str) -> float | None:
    """Converte o tamanho textual do `docker system df` (ex.: '1.5GB', '512MB', '0B') em GB. O
    docker usa potências de 1000 (SI) nesses rótulos. None se não parsear."""
    texto = raw.strip()
    if not texto:
        return None
    unidades = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
    numero = texto.rstrip("BKMGTkmgt")
    sufixo = texto[len(numero):].upper() or "B"
    if sufixo not in unidades:
        return None
    try:
        return round(float(numero) * unidades[sufixo] / 1e9, 2)
    except ValueError:
        return None


# rótulo do "Type" no `docker system df` → campo do nosso snapshot
_DF_TYPE_FIELD = {
    "Images": "images_gb",
    "Local Volumes": "volumes_gb",
    "Build Cache": "build_cache_gb",
}


def parse_docker_df(rc: int, stdout: str) -> DockerMetrics:
    """Parseia a saída JSON-por-linha de `docker system df`. rc!=0 (docker ausente) → tudo None.
    `reclaimable_gb` = soma do recuperável de cada tipo."""
    vazio = DockerMetrics(
        images_gb=None, build_cache_gb=None, volumes_gb=None, reclaimable_gb=None
    )
    if rc != 0:
        return vazio
    valores: dict[str, float | None] = {}
    reclaimable_total = 0.0
    tem_reclaimable = False
    for linha in stdout.splitlines():
        texto = linha.strip()
        if not texto:
            continue
        try:
            registro = json.loads(texto)
        except json.JSONDecodeError:
            continue
        if not isinstance(registro, dict):
            continue
        tipo = str(registro.get("Type", ""))
        campo = _DF_TYPE_FIELD.get(tipo)
        if campo is not None:
            valores[campo] = _size_to_gb(str(registro.get("Size", "")))
        # "Reclaimable" vem como ex.: "1.2GB (80%)" — pega só o tamanho antes do parêntese.
        recuperavel = str(registro.get("Reclaimable", "")).split("(")[0]
        gb = _size_to_gb(recuperavel)
        if gb is not None:
            reclaimable_total += gb
            tem_reclaimable = True
    if not valores and not tem_reclaimable:
        return vazio
    return DockerMetrics(
        images_gb=valores.get("images_gb"),
        build_cache_gb=valores.get("build_cache_gb"),
        volumes_gb=valores.get("volumes_gb"),
        reclaimable_gb=round(reclaimable_total, 2) if tem_reclaimable else None,
    )


def read_docker(*, df: DockerDf | None = None) -> DockerMetrics:
    rc, stdout = (df or _docker_df)()
    return parse_docker_df(rc, stdout)


def collect(
    *,
    disk: DiskUsageReader | None = None,
    load: LoadReader | None = None,
    cores: CoresReader | None = None,
    proc: ProcReader | None = None,
    df: DockerDf | None = None,
) -> EnvSnapshot:
    """Monta o snapshot inteiro. Cada bloco degrada sozinho — a função SEMPRE retorna (nunca lança),
    então a rota /env nunca 500. Os leitores são injetáveis p/ teste."""
    return EnvSnapshot(
        disk=read_disk(reader=disk),
        cpu=read_cpu(load=load, cores=cores),
        memory=read_memory(reader=proc),
        docker=read_docker(df=df),
    )
