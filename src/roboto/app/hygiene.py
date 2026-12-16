"""Higiene de ambiente da frota (#469/#470/#471): GC do docker + reaper de efêmeros/worktrees +
guarda de disco PRÉ-CI. OPERAÇÕES chamáveis, DETERMINÍSTICAS (limiar, nunca LLM) e AUDITADAS.

Pedido do dono (incidente real): o disco da frota chegou a 92% e MATOU a CI (`No space left on
device` ao subir o postgres no `service_provision`). Causa: acúmulo de (a) build cache do docker
(~72GB), (b) imagens dangling (~134), (c) **522 volumes efêmeros** (`roboto-run*-{postgres,redis}`
que o `service_provision` cria e nunca limpava). Limpeza manual liberou ~90GB. Aqui automatizamos —
seguro, auditado, determinístico.

SEGURANÇA PRIMEIRO: NUNCA podamos volumes da ALLOWLIST (os duráveis da frota: ``*_work``,
``*_pgdata``, ``*_bot_claude``, ``*_engine_conv``, ``*_vscode``), containers RODANDO, imagens EM USO
nem worktree/clone ATIVO. Quando a checagem é ambígua, PULA e loga (erra p/ não apagar).

Leitores INJETÁVEIS (``docker``/``disk``/``now``) → testável sem docker/disco/relógio real (espelha
o estilo de ``service_provision`` e ``env_metrics``). Este módulo NÃO roda laço periódico (isso é o
#472): só expõe as operações + o hook pré-CI; o chamador agenda e consome os relatórios.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from roboto.app.env_metrics import DiskMetrics, read_disk

# docker injetável, igual ao service_provision: (args) -> (rc, saída combinada stdout+stderr)
Docker = Callable[[list[str]], tuple[int, str]]
# leitor de disco injetável (reusa o de env_metrics): devolve DiskMetrics|None (None = SO recusou)
DiskReader = Callable[[], DiskMetrics | None]
# relógio injetável (epoch em segundos) p/ reaper por-idade testável sem sleep
NowReader = Callable[[], float]

# ---- política (defaults do ADR #466; configuráveis via config.py / env) ----------------------
GC_PCT_DEFAULT = 85.0  # disco ≥ isto → roda GC (poda o recuperável)
ABORT_PCT_DEFAULT = 92.0  # disco ≥ isto (após GC) → guarda ABORTA a CI (sem espaço p/ subir svc)
BUILD_CACHE_CAP_GB_DEFAULT = 20.0  # mantém o build cache abaixo deste teto
WORKTREE_MAX_AGE_DAYS_DEFAULT = 7  # worktree/clone sem uso há mais que isto → recolhe

# prefixo dos efêmeros do service_provision (containers/volumes do CI por-run)
_EPHEMERAL_PREFIX = "roboto-run"

# ALLOWLIST — sufixos dos volumes DURÁVEIS da frota que NUNCA podem ser podados. Nome do volume
# costuma ser ``<projeto>_<sufixo>`` (docker-compose prefixa pelo projeto); casamos pelo SUFIXO.
_PROTECTED_SUFFIXES = ("_work", "_pgdata", "_bot_claude", "_engine_conv", "_vscode")


@dataclass(frozen=True)
class CleanupReport:
    """Auditoria de UMA limpeza: o que foi removido + quanto liberou. Determinístico e serializável
    (o chamador anexa ao feed do run / consome no laço do #472). ``errors`` guarda o que degradou
    (docker ausente, item pulado) sem derrubar a operação."""

    operation: str  # "gc_docker" | "reap_worktrees"
    removed: dict[str, list[str]] = field(default_factory=dict)  # categoria → itens removidos
    freed_gb: float = 0.0  # GB liberados (estimativa; 0 quando o docker não reporta)
    skipped: list[str] = field(default_factory=list)  # itens PULADOS por segurança (auditoria)
    errors: list[str] = field(default_factory=list)  # degradações (docker ausente, falha parcial)

    def total_removed(self) -> int:
        return sum(len(v) for v in self.removed.values())

    def to_dict(self) -> dict[str, object]:
        return {
            "operation": self.operation,
            "removed": self.removed,
            "freed_gb": round(self.freed_gb, 2),
            "skipped": self.skipped,
            "errors": self.errors,
        }


@dataclass(frozen=True)
class GuardResult:
    """Resultado da guarda de disco PRÉ-CI. ``ok=False`` ⇒ NÃO provisionar: ``reason`` é a mensagem
    pronta p/ o feed (⚠️). ``report`` traz o GC que a guarda tentou (quanto liberou)."""

    ok: bool
    disk_pct: float | None  # % de uso APÓS o GC (None = disco não legível → degrada OK)
    reason: str = ""  # mensagem pronta p/ o feed quando ok=False
    report: CleanupReport | None = None  # o GC rodado (se rodou)


def is_protected(volume_name: str) -> bool:
    """ALLOWLIST: o volume é DURÁVEL (nunca podar)? Casa pelos sufixos da frota (``*_work``,
    ``*_pgdata``, ``*_bot_claude``, ``*_engine_conv``, ``*_vscode``). Puro/determinístico — testar
    duro. Efêmeros ``roboto-run*`` NÃO batem (são podáveis)."""
    nome = volume_name.strip()
    if not nome:
        return False
    return any(nome.endswith(suf) for suf in _PROTECTED_SUFFIXES)


def _run(docker: Docker, args: list[str]) -> tuple[int, str]:
    """Chama o docker injetado; degrada (rc=127) se o leitor lançar (defensivo — o do
    service_provision já trata FileNotFoundError, mas um fake pode lançar)."""
    try:
        return docker(args)
    except FileNotFoundError:
        return 127, "docker não encontrado"


def _parse_size_gb(raw: str) -> float:
    """Tamanho textual do docker (ex.: '1.5GB', '512MB', '0B') → GB (SI, base 1000, como o docker
    rotula). 0.0 se não parsear (estimativa de auditoria, nunca derruba)."""
    texto = raw.strip()
    if not texto:
        return 0.0
    unidades = {"B": 1.0, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
    numero = texto.rstrip("BKMGTkmgt")
    sufixo = texto[len(numero):].upper() or "B"
    if sufixo not in unidades:
        return 0.0
    try:
        return round(float(numero) * unidades[sufixo] / 1e9, 4)
    except ValueError:
        return 0.0


def _reclaimed_gb(out: str) -> float:
    """Lê o 'Total reclaimed space: X' que os ``docker * prune`` imprimem no fim. 0.0 se ausente."""
    for linha in out.splitlines():
        texto = linha.strip()
        if texto.lower().startswith("total reclaimed space:"):
            return _parse_size_gb(texto.split(":", 1)[1])
    return 0.0


def _ephemeral_stopped_containers(docker: Docker) -> list[str]:
    """IDs dos containers EFÊMEROS (``roboto-run*``) PARADOS (exited) — podáveis. Containers RODANDO
    NÃO entram (o filtro status=exited garante). Degrada p/ [] sem docker."""
    rc, out = _run(
        docker, ["ps", "-aq", "--filter", f"name={_EPHEMERAL_PREFIX}", "--filter", "status=exited"]
    )
    if rc != 0:
        return []
    return [i for i in out.split() if i]


def _unreferenced_volumes(docker: Docker) -> list[str]:
    """Volumes DANGLING (não referenciados por NENHUM container) — o alvo seguro da poda. Containers
    rodando/paradós referenciam seus volumes, então estes NÃO aparecem aqui. Ainda assim filtramos a
    ALLOWLIST por cima (cinto e suspensório). Degrada p/ [] sem docker."""
    rc, out = _run(docker, ["volume", "ls", "-q", "--filter", "dangling=true"])
    if rc != 0:
        return []
    return [v for v in out.split() if v]


def gc_docker(docker: Docker, *, cache_cap_gb: float = BUILD_CACHE_CAP_GB_DEFAULT) -> CleanupReport:
    """GC do docker (determinístico, auditado). Na ordem: (1) build cache — poda acima do teto
    ``cache_cap_gb`` (``--keep-storage``); (2) imagens dangling (``image prune``); (3) containers
    efêmeros ``roboto-run*`` PARADOS; (4) volumes DANGLING, EXCLUINDO a ALLOWLIST (duráveis).

    SEGURANÇA: a poda de volume é SELETIVA por id (nunca ``volume prune`` cego, que mataria um
    durável recém-desreferenciado) e cada id passa por ``is_protected`` antes. Degrada sem docker
    (rc=127) → relatório vazio com erro anotado (nunca crasha)."""
    report = CleanupReport(operation="gc_docker")
    freed = 0.0

    # (1) build cache: mantém abaixo do teto. --keep-storage preserva os GB mais quentes (cache útil
    # das builds recentes) e poda só o excedente — não zera o cache (senão toda build vira fria).
    keep_bytes = int(max(cache_cap_gb, 0.0) * 1e9)
    rc, out = _run(docker, ["builder", "prune", "-f", f"--keep-storage={keep_bytes}"])
    if rc == 0:
        gb = _reclaimed_gb(out)
        freed += gb
        report.removed["build_cache"] = [f"keep<{cache_cap_gb:g}GB (~{gb:g}GB liberados)"]
    elif rc == 127:
        report.errors.append("docker ausente — GC pulado")
        return CleanupReport(operation="gc_docker", errors=report.errors)
    else:
        report.errors.append(f"builder prune falhou (rc={rc})")

    # (2) imagens dangling (<none>): seguras — só as SEM tag e SEM container usando.
    rc, out = _run(docker, ["image", "prune", "-f"])
    if rc == 0:
        gb = _reclaimed_gb(out)
        freed += gb
        report.removed["dangling_images"] = [f"~{gb:g}GB liberados"]
    else:
        report.errors.append(f"image prune falhou (rc={rc})")

    # (3) containers efêmeros roboto-run* PARADOS. Seletivo por id (status=exited) — NUNCA toca um
    # container rodando (o filtro exclui). ``container prune`` cego também só pega parados, mas ser
    # seletivo deixa a auditoria por-id e evita qualquer corrida com um run vivo homônimo.
    parados = _ephemeral_stopped_containers(docker)
    if parados:
        rc, _ = _run(docker, ["rm", "-f", *parados])
        if rc == 0:
            report.removed["ephemeral_containers"] = parados
        else:
            report.errors.append(f"rm de containers efêmeros falhou (rc={rc})")

    # (4) volumes DANGLING, EXCLUINDO a allowlist. Seletivo por id + is_protected por cima. Os
    # 522 volumes efêmeros do incidente eram roboto-run*-{postgres,redis} desreferenciados → entram
    # aqui; os duráveis (*_work/*_pgdata/...) são pulados e AUDITADOS em ``skipped``.
    dangling = _unreferenced_volumes(docker)
    podaveis = [v for v in dangling if not is_protected(v)]
    protegidos = [v for v in dangling if is_protected(v)]
    report.skipped.extend(f"volume protegido: {v}" for v in protegidos)
    if podaveis:
        removidos: list[str] = []
        for vol in podaveis:
            rc, out = _run(docker, ["volume", "rm", vol])
            if rc == 0:
                removidos.append(vol)
            else:
                report.errors.append(f"volume rm {vol} falhou (rc={rc})")
        report.removed["ephemeral_volumes"] = removidos

    return CleanupReport(
        operation="gc_docker",
        removed=report.removed,
        freed_gb=round(freed, 2),
        skipped=report.skipped,
        errors=report.errors,
    )


def disk_guard(
    disk_reader: DiskReader,
    docker: Docker,
    *,
    gc_pct: float = GC_PCT_DEFAULT,
    abort_pct: float = ABORT_PCT_DEFAULT,
    cache_cap_gb: float = BUILD_CACHE_CAP_GB_DEFAULT,
) -> GuardResult:
    """Guarda de disco PRÉ-CI (determinística). Lê o disco; se ≥ ``gc_pct`` roda o ``gc_docker`` e
    RE-LÊ; se ainda ≥ ``abort_pct`` devolve FALHA com ``reason`` pronta p/ o feed (⚠️) — o chamador
    NÃO provisiona (evita o ``No space left`` mudo ao subir o postgres). Disco ilegível → degrada OK
    (não bloqueia a CI por não saber o disco). Só roda GC quando precisa (barato no caso comum)."""
    antes = disk_reader()
    if antes is None:
        return GuardResult(ok=True, disk_pct=None)  # sem leitura → não bloqueia

    if antes.percent < gc_pct:
        return GuardResult(ok=True, disk_pct=antes.percent)  # folgado: nem roda GC

    # apertado: roda GC e re-afere
    report = gc_docker(docker, cache_cap_gb=cache_cap_gb)
    depois = disk_reader()
    pct = depois.percent if depois is not None else antes.percent

    if pct >= abort_pct:
        reason = (
            f"⚠️ CI não iniciado: disco a {pct:g}% (sem espaço p/ subir serviços) — "
            f"limpeza liberou {report.freed_gb:g} GB, ainda insuficiente."
        )
        return GuardResult(ok=False, disk_pct=pct, reason=reason, report=report)

    return GuardResult(ok=True, disk_pct=pct, report=report)


def guard_disk_precheck(
    docker: Docker,
    *,
    disk_reader: DiskReader | None = None,
    gc_pct: float = GC_PCT_DEFAULT,
    abort_pct: float = ABORT_PCT_DEFAULT,
    cache_cap_gb: float = BUILD_CACHE_CAP_GB_DEFAULT,
) -> GuardResult:
    """Fachada p/ o chamador real (pr_cycle): default = disco da raiz via ``env_metrics.read_disk``.
    Mantém ``disk_guard`` puro (leitor injetado) p/ teste."""
    reader: DiskReader = disk_reader or (lambda: read_disk("/"))
    return disk_guard(
        reader, docker, gc_pct=gc_pct, abort_pct=abort_pct, cache_cap_gb=cache_cap_gb
    )


# ---- reaper de worktrees/clones velhos em /work (#471) ---------------------------------------
# COMPLEMENTA o reaper por-registro (workspace.reconcile_worktrees / loops.process_worktree_reaper),
# que recolhe worktree de run NÃO-ativo no DB. Aqui o eixo é IDADE no disco: diretórios run-* sob
# ``/work/.worktrees`` sem uso há > max_age_days. CONSERVADOR: pula os jovens, e pula qualquer um
# que o chamador marque como ATIVO (run vivo / workdir atual). Nunca mexe no clone principal nem
# fora de .worktrees. Em dúvida, PULA e loga (erra p/ não apagar árvore com trabalho não-empurrado).

_SECONDS_PER_DAY = 86400.0


def _worktree_dirs(root: str) -> list[tuple[str, int]]:
    """Lista ``(path, run_id)`` dos worktrees isolados sob ``{root}/.worktrees/<repo>/run-<id>``. O
    ``<repo>`` é ``owner/name`` (DOIS níveis), então varremos recursivo e pegamos só o diretório
    cujo nome-folha é ``run-<digits>`` — nunca o clone principal. [] se ``.worktrees`` não existe.
    Determinístico (ordenado por path). NÃO desce PARA DENTRO do ``run-*`` (o rmtree o poda)."""
    base = os.path.join(root.rstrip("/"), ".worktrees")
    achados: list[tuple[str, int]] = []
    if not os.path.isdir(base):
        return achados
    for atual, subdirs, _arquivos in os.walk(base):
        mantidos: list[str] = []
        for nome in sorted(subdirs):
            if nome.startswith("run-") and nome[len("run-"):].isdigit():
                achados.append((os.path.join(atual, nome), int(nome[len("run-"):])))
            else:
                mantidos.append(nome)  # continua descendo só nos não-run (owner/name)
        subdirs[:] = mantidos  # não entra nos run-* (o rmtree cuida do conteúdo)
    achados.sort()
    return achados


def _age_days(path: str, now: float) -> float | None:
    """Idade (dias) do diretório pelo mtime. None se o SO recusar (→ o chamador PULA por segurança —
    não sabemos a idade, não apagamos)."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    return max(now - mtime, 0.0) / _SECONDS_PER_DAY


def reap_worktrees(
    root: str = "/work",
    *,
    max_age_days: int = WORKTREE_MAX_AGE_DAYS_DEFAULT,
    now: NowReader | None = None,
    active_run_ids: set[int] | None = None,
) -> CleanupReport:
    """Reaper por-IDADE de worktrees/clones efêmeros sob ``{root}/.worktrees`` (#471). Remove só os
    diretórios ``run-<id>`` com mtime > ``max_age_days`` E cujo run NÃO está ATIVO
    (``active_run_ids`` = runs vivos / workdir atual — passado pelo chamador). CONSERVADOR: pula
    jovens, ativos e qualquer um cuja idade não dê p/ ler (loga em ``skipped``). NUNCA toca o clone
    principal nem diretório fora de ``run-*``. Não bloqueia: erros viram ``errors``/``skipped``."""
    agora = (now or time.time)()
    ativos = active_run_ids or set()
    report_removed: dict[str, list[str]] = {}
    removidos: list[str] = []
    pulados: list[str] = []
    erros: list[str] = []

    for caminho, run_id in _worktree_dirs(root):
        if run_id in ativos:
            pulados.append(f"{caminho}: run ativo")
            continue
        idade = _age_days(caminho, agora)
        if idade is None:
            pulados.append(f"{caminho}: idade ilegível (pulado por segurança)")
            continue
        if idade <= max_age_days:
            pulados.append(f"{caminho}: jovem ({idade:.1f}d ≤ {max_age_days}d)")
            continue
        try:
            shutil.rmtree(caminho)
            removidos.append(caminho)
        except OSError as exc:
            erros.append(f"{caminho}: falha ao remover ({type(exc).__name__})")

    if removidos:
        report_removed["old_worktrees"] = removidos
    return CleanupReport(
        operation="reap_worktrees",
        removed=report_removed,
        skipped=pulados,
        errors=erros,
    )
