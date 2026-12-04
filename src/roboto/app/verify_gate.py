"""Gate de VERIFICABILIDADE (Verifier's Law aplicada): classifica cada critério/bloqueador pelo
quão o FLEET consegue verificá-lo, e decide a rota. Shift-left: roda no REFINO (antes de gastar
impl) e como rede de segurança no REVIEW. Determinístico-primeiro: heurística por palavra-chave
(testável, sem LLM); o LLM pode REFINAR a classificação depois, mas o default é determinístico.

Base teórica: Jason Wei, "Asymmetry of verification & verifier's law" — a facilidade de a IA
resolver ∝ verificabilidade; e dá p/ EMPURRAR a fronteira construindo o verificador (teste/browser).
Ver [[pwa-torre-controle]] (ponto de inflexão) e [[determinismo-primeiro]].
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum


class VerifyTier(StrEnum):
    CODIGO = "codigo"  # verificável AGORA pelos portões (CI/review/code-intel) — fleet resolve
    ESFORCO = "esforco"  # não verificável hoje, MAS o fleet pode CONSTRUIR o verificador (teste/
    #                      reprodutor/browser headless) antes de resolver — empurra a fronteira
    HUMANO = "humano"  # IRREDUTÍVEL p/ o fleet: device físico real, QA manual, decisão de produto,
    #                    julgamento subjetivo ("feel"), dependência externa inalcançável


# Sinais de HUMANO (irredutível): device físico, manual, decisão de produto, subjetivo. Palavra
# INTEIRA (\b) p/ não casar dentro de outra. Ordem: humano vence esforço vence código.
_HUMANO = re.compile(
    r"\b(aparelho|aparelhos|celular|smartphone|iphone|ipad|dispositivo real|dispositivos reais|"
    r"device real|devices reais|físic[oa]s?|hardware real|manualmente|qa manual|teste manual|"
    r"homologa\w*|decis[ãa]o de produto|definir (?:o )?fluxo|stakeholder|"
    r"aprova\w* do (?:cliente|lojista|dono)|subjetiv\w*|est[ée]tic\w*|\bUX\b|parecer humano|"
    r"julgamento)\b",
    re.IGNORECASE,
)
# Sinais de ESFORÇO (verificável construindo o verificador): reproduzir em browser/e2e/screenshot.
_ESFORCO = re.compile(
    r"\b(reproduz\w*|e2e|end-to-end|playwright|navegador|browser|headless|screenshot|"
    r"print da tela|renderiza\w*|no chrome|na p[áa]gina|header\b|permissions-policy|csp\b)\b",
    re.IGNORECASE,
)


# seção "Critérios de aceite" do DoR (até o próximo ## ou fim) + os itens "- [ ]" dentro dela.
_CRIT_SECTION = re.compile(
    r"#+\s*Crit[ée]rios de aceite(.*?)(?:\n#+\s|\Z)", re.IGNORECASE | re.DOTALL
)
_CHECKBOX = re.compile(r"^\s*-\s*\[.?\]\s*(.+?)\s*$", re.MULTILINE)


def extract_criteria(body: str) -> list[str]:
    """Os critérios de aceite ('- [ ] …' sob '## Critérios de aceite') do corpo do DoR. Vazio se não
    houver a seção — o chamador então não roteia nada (puro, p/ o gate shift-left no refino)."""
    m = _CRIT_SECTION.search(body or "")
    if not m:
        return []
    return [x.strip() for x in _CHECKBOX.findall(m.group(1)) if x.strip()]


def classify(text: str) -> VerifyTier:
    """Tier de verificabilidade de UM critério/bloqueador (heurística determinística)."""
    if _HUMANO.search(text or ""):
        return VerifyTier.HUMANO
    if _ESFORCO.search(text or ""):
        return VerifyTier.ESFORCO
    return VerifyTier.CODIGO


# CATEGORIA do irredutível — p/ CONVERGIR needs-human numa issue canônica por tipo (dedup) em vez de
# duplicar uma por PR. Ordem = prioridade (device vence qa vence produto vence ux). Determinístico.
_CATEGORIAS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("device", re.compile(
        r"\b(aparelho|aparelhos|celular|smartphone|iphone|ipad|android|ios|dispositivo real|"
        r"dispositivos reais|device real|devices reais|físic[oa]s?|hardware real)\b",
        re.IGNORECASE)),
    ("qa", re.compile(
        r"\b(manualmente|qa manual|teste manual|homologa\w*)\b", re.IGNORECASE)),
    ("produto", re.compile(
        r"\b(decis[ãa]o de produto|definir (?:o )?fluxo|stakeholder|"
        r"aprova\w* do (?:cliente|lojista|dono))\b", re.IGNORECASE)),
    ("ux", re.compile(
        r"\b(subjetiv\w*|est[ée]tic\w*|\bUX\b|parecer humano|julgamento)\b", re.IGNORECASE)),
)
_CANONICAL_LABEL_PREFIX = "needs-human:"


def human_category(text: str) -> str:
    """Categoria estável de um bloqueador IRREDUTÍVEL (device/qa/produto/ux), p/ convergir a
    needs-human numa issue canônica por tipo. Default 'geral' se humano mas sem categoria clara."""
    for cat, rx in _CATEGORIAS:
        if rx.search(text or ""):
            return cat
    return "geral"


def canonical_human_label(category: str) -> str:
    """Label que MARCA a issue canônica de uma categoria de needs-human (ex.: 'needs-human:device').
    O harness procura por ela antes de abrir outra needs-human → converge em vez de duplicar."""
    return _CANONICAL_LABEL_PREFIX + category


@dataclass(frozen=True)
class GateVerdict:
    """Decisão do gate p/ um conjunto de critérios/bloqueadores.

    ``dispatch`` = o fleet deve seguir (há trabalho verificável). ``needs_human`` = itens
    irredutíveis a encaminhar pro humano (issue needs-human). ``esforco`` = itens que o fleet deve
    atacar CONSTRUINDO o verificador antes. ``bloqueia`` = há humano que IMPEDE (tudo é humano)."""

    codigo: list[str] = field(default_factory=list)
    esforco: list[str] = field(default_factory=list)
    humano: list[str] = field(default_factory=list)

    @property
    def dispatch(self) -> bool:
        # segue se há QUALQUER coisa verificável (código ou esforço); humano vira issue à parte
        return bool(self.codigo or self.esforco)

    @property
    def needs_human(self) -> bool:
        return bool(self.humano)

    @property
    def tudo_humano(self) -> bool:
        # a issue INTEIRA é irredutível (nada p/ o fleet fazer) → não despacha; vira needs-human
        return bool(self.humano) and not self.codigo and not self.esforco


def evaluate(itens: list[str]) -> GateVerdict:
    """Classifica cada item e agrupa por tier (puro; o chamador faz o I/O: criar issue/despacho)."""
    cod: list[str] = []
    esf: list[str] = []
    hum: list[str] = []
    for it in itens:
        t = classify(it)
        (cod if t is VerifyTier.CODIGO else esf if t is VerifyTier.ESFORCO else hum).append(it)
    return GateVerdict(codigo=cod, esforco=esf, humano=hum)


def needs_human_body(origem: int, humano: list[str]) -> str:
    """Corpo da issue needs-human: o que o fleet NÃO consegue verificar, pro humano agir."""
    itens = "\n".join(f"- {h}" for h in humano) or "- (ver origem)"
    return (
        f"Itens que o fleet **não consegue verificar sozinho** (device físico real, QA manual, "
        f"decisão de produto ou julgamento) — encaminhados da #{origem}:\n\n{itens}\n\n"
        f"O fleet entregou a parte automatizável; isto precisa de **você**.\n\nParte da #{origem}."
    )
