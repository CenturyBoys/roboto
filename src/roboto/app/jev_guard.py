"""Risk-tiering determinístico (Trilha H — jev-guard).

O output do motor é PROPOSTA; antes do gate humano (merge), o fleet **classifica o risco** da
mudança pelos ARQUIVOS que ela toca — determinístico, sem LLM. O nível é **surfado** (badge no
cockpit + seção no PR) pra o humano saber onde olhar com mais cuidado. Conservador: **não bloqueia**
o fluxo normal; só chama atenção. Escalada automática (alto → espera OK) fica como toggle follow-up.

`alto` = toca caminho sensível (migrations, CI/CD, infra, deploy, auth/segurança, deps). `medio` =
mudança ampla (muitos arquivos). `baixo` = o resto.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# (regex no path, motivo legível). Caminhos cuja mudança tem impacto alto/irreversível na prática.
_SENSITIVE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|/)migrations?/"), "mexe em migrations (schema do banco)"),
    (re.compile(r"(^|/)\.github/workflows/"), "mexe em CI/CD (workflows)"),
    (re.compile(r"(^|/)(Dockerfile|docker-compose)", re.I), "mexe em build/runtime (Docker)"),
    (re.compile(r"\.tf$|(^|/)terraform/"), "mexe em infraestrutura (IaC)"),
    (re.compile(r"(^|/)(deploy|k8s|helm|charts)/", re.I), "mexe em deploy"),
    (re.compile(r"auth|security|secret|credential|senha|password|login", re.I),
     "toca autenticação/segurança"),
    (re.compile(r"(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|poetry\.lock|Cargo\.lock)$"),
     "mexe em dependências (lockfile)"),
)
# acima disto, uma mudança é "ampla" mesmo sem caminho sensível → risco médio.
_WIDE_FILE_COUNT = 8

# SINAIS ARQUITETURAIS (#455): patch PEQUENO que toca contrato/camada central é DIFÍCIL — o agente
# tende a patchear a camada errada (sintoma vs raiz). Base: 'Beyond Resolution Rates' (arXiv
# 2604.02547) — 10/12 tasks não-resolvidas eram ≤10 linhas/1 arquivo mas na camada errada. Tamanho
# NÃO é sinal de facilidade; contrato central + fan-in + nº de camadas predizem melhor.
_CONTRACT: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|/)(port|ports|interface|interfaces|contract|contracts)\.(py|ts|go|rs)$", re.I),
     "toca um CONTRATO/porta (interface central — alto fan-in)"),
    (re.compile(r"\.d\.ts$|(^|/)types?\.(ts|py)$|(^|/)schema[s]?\.(py|ts|sql|graphql)$", re.I),
     "toca o SCHEMA/tipos (muitos dependem)"),
    (re.compile(r"(^|/)(core|shared|common|base|lib|kernel|domain)/", re.I),
     "toca camada CENTRAL (core/shared/base — mudança irradia)"),
    (re.compile(r"(^|/)__init__\.py$|(^|/)index\.(ts|js)$", re.I),
     "toca barrel/re-export (contrato do módulo)"),
)
# nº de "camadas" (top-level dirs distintos) acima do qual a mudança atravessa fronteiras demais.
_LAYER_SPREAD = 4


def _top_dirs(files: list[str]) -> set[str]:
    """Top-level dirs distintos tocados (proxy de 'camadas' atravessadas)."""
    return {(p.split("/", 1)[0] if "/" in p else "") for p in files}


def architectural_signals(files: list[str]) -> list[str]:
    """Sinais de DIFICULDADE ARQUITETURAL (não de tamanho): contrato/porta, schema/tipos, camada
    central, barrel, ou spread por muitas camadas. Determinístico, pelos paths. Pura/testável."""
    out: list[str] = []
    for path in files:
        for rx, motivo in _CONTRACT:
            if rx.search(path) and motivo not in out:
                out.append(motivo)
    if len({d for d in _top_dirs(files) if d}) >= _LAYER_SPREAD:
        out.append(f"atravessa {_LAYER_SPREAD}+ camadas (top-level dirs) — risco de camada errada")
    return out


@dataclass(frozen=True)
class RiskAssessment:
    """Nível de risco + motivos (pra surfar no PR/cockpit). `escalate` = candidato a gate humano."""

    level: str  # "baixo" | "medio" | "alto"
    reasons: list[str] = field(default_factory=list)

    @property
    def escalate(self) -> bool:
        return self.level == "alto"


def files_from_diff(diff: str) -> list[str]:
    """Extrai os paths tocados de um diff unificado (linhas `diff --git a/x b/x`)."""
    files: list[str] = []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            # 'diff --git a/path b/path' → pega o lado b/
            parts = line.split(" b/", 1)
            if len(parts) == 2 and parts[1] not in files:
                files.append(parts[1])
    return files


def assess(files: list[str]) -> RiskAssessment:
    """Classifica o risco da mudança pelos arquivos tocados (determinístico). Caminho sensível OU
    sinal ARQUITETURAL (contrato/camada central — mesmo com patch pequeno, #455) → alto; mudança
    ampla → médio; resto → baixo. O 'alto' por arquitetura é o que a pesquisa pede p/ não deixar o
    agente patchear a camada errada em silêncio."""
    reasons: list[str] = []
    for path in files:
        for rx, motivo in _SENSITIVE:
            if rx.search(path) and motivo not in reasons:
                reasons.append(motivo)
    reasons.extend(architectural_signals(files))  # patch pequeno em contrato central = difícil
    if reasons:
        return RiskAssessment(level="alto", reasons=reasons)
    if len(files) > _WIDE_FILE_COUNT:
        return RiskAssessment(level="medio", reasons=[f"mudança ampla ({len(files)} arquivos)"])
    return RiskAssessment(level="baixo", reasons=[])
