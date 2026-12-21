"""Saúde da frota (#476): tick DETERMINÍSTICO que lê o estado dos runs e publica um relatório —
runs **rodando**, **parados/zumbis**, **precisam de humano** e **falhas por categoria**.

Determinismo primeiro (AGENTS.md): NÃO é um agente LLM nem um segundo "corretor". Só LÊ, classifica
e mostra. A correção continua com os donos atuais (watchdog de run, reconcile, graph-doctor); o caso
sem dono automático é escalado pro humano. Núcleo PURO (sem I/O) — o chamador (tick em runtime)
busca runs/eventos/dead-letters e passa pra cá; testável e roda mesmo com o motor indisponível.

Antes disso, a saúde era inspecionada à mão (queries no Postgres). Isto consolida numa visão só.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from roboto.app.provider_errors import classify_provider_error
from roboto.app.transient import is_transient
from roboto.orchestrator.model import Run, RunState

if TYPE_CHECKING:
    from roboto.orchestrator.store import Store

# estados NÃO-terminais: um run aqui parado além do limite é zumbi/atenção (os terminais saíram).
_NON_TERMINAL = frozenset({
    RunState.QUEUED, RunState.RUNNING, RunState.WAITING, RunState.VERIFYING,
})

# limite de "parado" POR estado (segundos). Default documentado; o chamador pode sobrescrever.
# RUNNING usa o MESMO limite de zumbi do watchdog (passado pelo chamador). WAITING/VERIFYING toleram
# mais (esperam gate humano/CI); QUEUED não deveria ficar preso.
DEFAULT_LIMITS_S: dict[str, float] = {
    "queued": 15 * 60,
    "running": 20 * 60,
    "waiting": 6 * 60 * 60,
    "verifying": 60 * 60,
}

# --- categorização de FALHA (regras puras; reusa is_transient/classify_provider_error) -----------

CAT_DIFF_VAZIO = "diff_vazio"
CAT_AUTH = "auth"
CAT_WORKTREE = "worktree"
CAT_REVIEW_BLOCKER = "review_blocker"
CAT_GATE_REPO = "gate_do_repo"
CAT_PROVEDOR_TRANSITORIO = "provedor_transitorio"
CAT_DESCONHECIDA = "desconhecida"


def categorize_failure(text: str) -> str:
    """Classifica o MOTIVO de uma falha de run numa categoria determinística (sem LLM). O que não
    casar vira ``desconhecida`` (e conta como 'precisa de humano'). Reusa os detectores existentes
    (``is_transient``/``classify_provider_error``) em vez de duplicar os padrões."""
    low = (text or "").lower()
    if "diff vazio" in low or "não editou nada" in low or "nao editou nada" in low:
        return CAT_DIFF_VAZIO
    if "oauth" in low or "authenticate" in low or "401" in low or "revoked" in low:
        return CAT_AUTH
    if "worktree" in low or "no such file" in low or "already used" in low:
        return CAT_WORKTREE
    if "sem aprovação" in low or "bloqueador" in low or "review reprovou" in low:
        return CAT_REVIEW_BLOCKER
    if any(g in low for g in ("doc-sync", "check:i18n", "i18n", "doc-guard", "pre-commit", "hook")):
        return CAT_GATE_REPO
    if classify_provider_error(text) is not None or is_transient(text):
        return CAT_PROVEDOR_TRANSITORIO
    return CAT_DESCONHECIDA


# --- relatório de saúde (núcleo puro) ------------------------------------------------------------


@dataclass(frozen=True)
class StuckRun:
    run_id: int
    repo: str
    issue_id: str
    agent: str
    state: str
    idle_s: float


@dataclass(frozen=True)
class HealthReport:
    rodando: int = 0
    parados: list[StuckRun] = field(default_factory=list)       # zumbis (sem pergunta pendente)
    precisam_humano: list[StuckRun] = field(default_factory=list)  # waiting c/ interação + review
    falhas_por_categoria: dict[str, int] = field(default_factory=dict)
    parcial: bool = False  # algum repo/issue falhou ao coletar → relatório INCOMPLETO (não zero)

    @property
    def saudavel(self) -> bool:
        return not self.parados and not self.precisam_humano and not self.parcial


def _idle_seconds(run: Run, now: datetime, last_event_at: dict[int, datetime]) -> float:
    """Idade do run = agora − último evento de sessão (fallback updated_at), como no watchdog."""
    ref = last_event_at.get(run.id) or run.updated_at
    return max(0.0, (now - ref).total_seconds())


def build_health_report(
    runs: list[Run],
    *,
    now: datetime,
    last_event_at: dict[int, datetime],
    pending_human_run_ids: frozenset[int],
    failure_texts: list[str],
    limits_s: dict[str, float] | None = None,
    partial: bool = False,
) -> HealthReport:
    """Núcleo PURO do tick de saúde. Recebe os runs NÃO-TERMINAIS (todos — a janela truncada
    deixaria o mais parado de fora) + o motivo das falhas recentes, e devolve o relatório.

    Regras: run não-terminal acima do limite do SEU estado = parado; waiting com interação pendente
    (``pending_human_run_ids``) = precisa de humano (não é zumbi). NÃO altera estado de run nenhum.
    ``partial`` sinaliza coleta incompleta (erro num repo) — melhor 'parcial' que mostrar zero.
    """
    limits = limits_s or DEFAULT_LIMITS_S
    rodando = 0
    parados: list[StuckRun] = []
    humano: list[StuckRun] = []
    for run in runs:
        if run.state not in _NON_TERMINAL:
            continue
        rodando += 1
        idle = _idle_seconds(run, now, last_event_at)
        sr = StuckRun(run.id, run.repo, run.issue_id, run.agent, run.state.value, idle)
        if run.id in pending_human_run_ids:
            humano.append(sr)  # waiting c/ pergunta pendente → humano, independente do tempo
            continue
        lim = limits.get(run.state.value, DEFAULT_LIMITS_S.get(run.state.value, 20 * 60))
        if idle >= lim:
            parados.append(sr)
    cats = Counter(categorize_failure(t) for t in failure_texts)
    # falha desconhecida conta como 'precisa de humano' (não some; alguém tem que olhar).
    return HealthReport(
        rodando=rodando,
        parados=parados,
        precisam_humano=humano,
        falhas_por_categoria=dict(cats),
        parcial=partial,
    )


async def collect_health_report(store: Store, tenant: str, now: datetime) -> HealthReport:
    """I/O fino em volta do núcleo: busca os runs NÃO-terminais + os motivos das falhas (dead-
    letters) e monta o relatório. Best-effort: erro na coleta marca ``parcial`` em vez de zerar.
    Usado pelo tick e pelo /overview.

    MVP: usa ``updated_at`` como idade (o núcleo faz o fallback) + dead-letters como fonte de falha.
    Refino (last_event_at por run, interação pendente=humano, falha por-run, grafo) é DoD aberto.
    """
    partial = False
    runs: list[Run] = []
    failure_texts: list[str] = []
    try:
        all_runs = await store.list_runs(tenant, 500)
        runs = [r for r in all_runs if r.state in _NON_TERMINAL]
    except Exception:  # noqa: BLE001 — coleta falhou → relatório parcial, não zero
        partial = True
    try:
        failure_texts = [dl.error for dl in await store.list_dead_letter(tenant)]
    except Exception:  # noqa: BLE001
        partial = True
    return build_health_report(
        runs, now=now, last_event_at={}, pending_human_run_ids=frozenset(),
        failure_texts=failure_texts, partial=partial,
    )


def report_to_json(report: HealthReport) -> dict[str, object]:
    """Serializa o relatório p/ a API (/overview) e o cockpit. Sem segredo (só ids/estados/cats)."""
    def _sr(s: StuckRun) -> dict[str, object]:
        return {"run_id": s.run_id, "repo": s.repo, "issue_id": s.issue_id,
                "agent": s.agent, "state": s.state, "idle_s": round(s.idle_s)}
    return {
        "rodando": report.rodando,
        "parados": [_sr(s) for s in report.parados],
        "precisam_humano": [_sr(s) for s in report.precisam_humano],
        "falhas_por_categoria": report.falhas_por_categoria,
        "parcial": report.parcial,
        "saudavel": report.saudavel,
    }


def format_health_summary(report: HealthReport) -> str:
    """Resumo escaneável p/ log/cockpit: 'X rodando, Y parados, Z humano' + categorias."""
    if report.saudavel and not report.falhas_por_categoria:
        return "🟢 frota saudável: nada rodando, nada parado."
    partes = [
        f"{report.rodando} rodando",
        f"{len(report.parados)} parados/zumbis",
        f"{len(report.precisam_humano)} precisam de humano",
    ]
    linha = "🩺 saúde: " + " · ".join(partes)
    if report.parcial:
        linha += " · ⚠️ relatório PARCIAL (falha ao coletar algum repo)"
    if report.falhas_por_categoria:
        cats = ", ".join(f"{k}={v}" for k, v in sorted(report.falhas_por_categoria.items()))
        linha += f"\n   falhas recentes por categoria: {cats}"
    return linha
