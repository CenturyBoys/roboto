"""Auditoria DETERMINÍSTICA de docs (Tier 2 da skill ``demote-docs``): detecta prosa TRANSITÓRIA em
docs canônicos (os que agentes LLM leem) por regex CALIBRADAS — sem LLM. Alimenta
``loops.process_doc_audit_tick``, que rascunha uma issue de demote.

As regras saíram da skill ``demote-docs`` (projeto claudete), validada em repo real
(CenturyBoys/roboto, pt-BR denso). Calibração embutida (anti-falso-positivo):
- marcadores CASE-SENSITIVE: ``FIXME``/``XXX``/``HACK`` como palavra; ``TODO`` só como ``TODO:``/
  ``TODO(`` — NUNCA ``TODO <substantivo>`` (em pt-BR é "todo"=cada/tudo);
- ``(#N)`` inline é PROVENIÊNCIA (atemporal), NÃO status: só a frase de status vivo é smell;
- ``domain_terms`` (do ``.docaudit.yml``) descarta vocabulário do produto (ex.: ``WIP`` Lean).

O detector é PRECISÃO-primeiro (o falso-positivo destrói a confiança): só sinais de alta confiança.
A reescrita editorial (Nível 3) é do humano — o harness só diagnostica e rascunha a tarefa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path


class SmellKind(StrEnum):
    """Assinatura de prosa transitória detectável determinísticamente."""

    todo_marker = "todo_marker"        # #3: TODO:/TODO(/FIXME/XXX/HACK (caixa alta)
    pr_status_vivo = "pr_status_vivo"  # #5: status VIVO de PR/issue (não proveniência (#N))
    changelog = "changelog"            # #4: seção de changelog/histórico de mudanças
    progresso = "progresso"            # #1: narração de migração/refatoração em curso
    data_stale = "data_stale"          # freshness-date vencida ("última revisão: AAAA-MM-DD")
    snapshot_progresso = "snapshot_progresso"  # #11: doc INTEIRO é snapshot de progresso


@dataclass(frozen=True)
class DocSmell:
    kind: SmellKind
    file: str
    line: int
    excerpt: str


@dataclass(frozen=True)
class DocAuditConfig:
    canonical_globs: tuple[str, ...] = ("docs/**/*.md", "AGENTS.md")
    domain_terms: frozenset[str] = frozenset()
    agent_index: str = "AGENTS.md"
    # freshness-date mais velha que isto → data_stale. Default curto: status apodrece em semanas;
    # referência quer folgado → override no `.docaudit.yml` quando o repo tem docs de status.
    stale_after_days: int = 90
    snapshot_markers_min: int = 8  # #11: >= isto marcadores de status + frase → doc-snapshot


# --- regras calibradas (ver demote-docs/reference/taxonomy.md) --------------------------------

# #3: FIXME/XXX/HACK como palavra (caixa alta); TODO SÓ como `TODO:`/`TODO(` — exclui o pt-BR
# "TODO <substantivo>" (ex.: "TODO commit", "TODO o setup"), que é "cada/tudo", não marcador.
_RE_TODO = re.compile(r"\b(?:FIXME|XXX|HACK)\b|(?<![A-Za-z])TODO(?=:|\()")
# #5: STATUS VIVO (não o `(#N)` inline de proveniência).
_RE_PR_STATUS = re.compile(
    r"\bPR\s*#\d+\s+(?:em review|aberto|aguardando)"
    r"|aguardando\s+(?:merge|aprova\w*|review)"
    r"|#\d+\s+(?:aberta|em review)",
    re.IGNORECASE,
)
# #4: cabeçalho de changelog/histórico de mudanças embutido num doc de referência.
_RE_CHANGELOG = re.compile(
    r"^\s*#+\s*(?:changelog|history|hist[óo]rico\s+de\s+(?:mudan|altera))",
    re.IGNORECASE,
)
# #1: narração de progresso (migração/refatoração em curso tratada como estado).
_RE_PROGRESSO = re.compile(
    r"estamos\s+(?:migrando|refatorando)"
    r"|em\s+processo\s+de\s+(?:migra|refatora)"
    r"|sendo\s+(?:refatorad|migrad)"
    r"|work\s+in\s+progress",
    re.IGNORECASE,
)
# freshness-date: "última revisão: 2026-10-23" / "last reviewed: ..." → compara com now.
_RE_FRESHNESS = re.compile(
    r"(?:[úu]ltima\s+revis[ãa]o|last\s+(?:reviewed|updated))[:\s]+(\d{4})-(\d{2})-(\d{2})",
    re.IGNORECASE,
)
# #11 (doc-level): muitos marcadores de status + frase de corte-no-tempo = snapshot de progresso.
_RE_STATUS_MARK = re.compile(r"[✅🟡❌🟢🔴⚪]")
_RE_SNAPSHOT_PHRASE = re.compile(
    r"est[áa]\s+no\s+sistema|o\s+que\s+(?:do\s+plano\s+)?falta|o\s+que\s+est[áa]\s+feito",
    re.IGNORECASE,
)
# conteúdo entre crases é EXEMPLO/referência, não prosa — some antes de casar os smells de linha
# (senão o doc que DOCUMENTA os smells, com `TODO:`/`aguardando merge` em exemplo, se auto-marca).
_RE_INLINE_CODE = re.compile(r"`[^`]*`")

_LINE_RULES: tuple[tuple[SmellKind, re.Pattern[str]], ...] = (
    (SmellKind.changelog, _RE_CHANGELOG),
    (SmellKind.pr_status_vivo, _RE_PR_STATUS),
    (SmellKind.todo_marker, _RE_TODO),
    (SmellKind.progresso, _RE_PROGRESSO),
)


def scan_text(
    text: str,
    path: str,
    *,
    domain_terms: frozenset[str] = frozenset(),
    now: date | None = None,
    stale_after_days: int = 90,
    snapshot_markers_min: int = 8,
) -> list[DocSmell]:
    """Varre o texto de UM doc e devolve os smells (com ``file:line``). PURO — sem I/O. Um hit cujo
    token esteja em ``domain_terms`` (vocabulário do produto) é descartado. ``now`` (opcional) liga
    a checagem de freshness-date vencida. Também detecta o smell #11 (doc-level): muitos marcadores
    de status + frase de corte-no-tempo = o doc INTEIRO é snapshot de progresso."""
    terms = {t.lower() for t in domain_terms}
    out: list[DocSmell] = []
    # #11 (doc-level, antes das linhas): tabela densa de status (✅/🟡/❌) + frase de snapshot.
    marcadores = len(_RE_STATUS_MARK.findall(text))
    if marcadores >= snapshot_markers_min and _RE_SNAPSHOT_PHRASE.search(text):
        out.append(DocSmell(
            kind=SmellKind.snapshot_progresso, file=path, line=1,
            excerpt=f"doc é snapshot de progresso ({marcadores} marcadores de status) — arquivar",
        ))
    for n, raw in enumerate(text.splitlines(), start=1):
        limpa = _RE_INLINE_CODE.sub(" ", raw)  # tira exemplos em `crase` antes de casar a prosa
        for kind, rex in _LINE_RULES:
            m = rex.search(limpa)
            if m is None:
                continue
            if m.group(0).lower().strip(":(") in terms:
                continue  # é termo de domínio do repo, não smell
            out.append(DocSmell(kind=kind, file=path, line=n, excerpt=raw.strip()[:120]))
        if now is not None:
            fm = _RE_FRESHNESS.search(raw)
            if fm is not None:
                try:
                    revisado = date(int(fm.group(1)), int(fm.group(2)), int(fm.group(3)))
                except ValueError:
                    revisado = None
                if revisado is not None and (now - revisado).days > stale_after_days:
                    idade = (now - revisado).days
                    out.append(DocSmell(
                        kind=SmellKind.data_stale, file=path, line=n,
                        excerpt=f"freshness vencida há {idade}d: {raw.strip()[:90]}",
                    ))
    return out


def load_config(root: str) -> DocAuditConfig:
    """Lê ``.docaudit.yml`` do repo (precedência) ou cai nos defaults. Determinístico. Campos
    ausentes/ilegíveis caem no default conservador — nunca explode."""
    base = DocAuditConfig()
    path = Path(root) / ".docaudit.yml"
    if not path.is_file():
        return base
    try:
        import yaml  # lazy (pesado)

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — config ilegível → default, não derruba o tick
        return base
    if not isinstance(data, dict):
        return base
    globs = data.get("canonical_globs")
    terms = data.get("domain_terms")
    idx = data.get("agent_index")
    stale = data.get("stale_after_days")
    snap = data.get("snapshot_markers_min")
    return DocAuditConfig(
        canonical_globs=(
            tuple(str(g) for g in globs) if isinstance(globs, list) and globs
            else base.canonical_globs
        ),
        domain_terms=(
            frozenset(str(t) for t in terms) if isinstance(terms, list) else base.domain_terms
        ),
        agent_index=str(idx) if isinstance(idx, str) and idx else base.agent_index,
        stale_after_days=int(stale) if isinstance(stale, int) else base.stale_after_days,
        snapshot_markers_min=int(snap) if isinstance(snap, int) else base.snapshot_markers_min,
    )


def scan_repo(
    root: str, config: DocAuditConfig | None = None, *, now: date | None = None
) -> dict[str, list[DocSmell]]:
    """Varre os docs canônicos do repo (glob da config) e devolve ``{path_relativo: [smells]}`` só
    p/ docs com algum smell. Casca de I/O; ``scan_text`` é o núcleo puro. Doc ilegível é pulado."""
    cfg = config or load_config(root)
    rootp = Path(root)
    por_doc: dict[str, list[DocSmell]] = {}
    seen: set[Path] = set()
    for glob in cfg.canonical_globs:
        for fp in sorted(rootp.glob(glob)):
            if not fp.is_file() or fp in seen:
                continue
            seen.add(fp)
            if "/archive/" in f"/{fp.as_posix()}/":
                continue  # docs já ARQUIVADOS saíram do índice — não re-flagar o que foi rebaixado
            try:
                text = fp.read_text(encoding="utf-8")
                rel = str(fp.relative_to(rootp))
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            smells = scan_text(
                text, rel, domain_terms=cfg.domain_terms, now=now,
                stale_after_days=cfg.stale_after_days,
                snapshot_markers_min=cfg.snapshot_markers_min,
            )
            if smells:
                por_doc[rel] = smells
    return por_doc


def format_demote_body(candidatos: dict[str, list[DocSmell]], *, limiar: int) -> str:
    """Corpo da issue de demote: por doc candidato, os smells em ``file:line``. Determinístico."""
    linhas = [
        "Auditoria determinística de docs (skill `demote-docs`, Tier 2): docs canônicos com prosa "
        f"**transitória** acima do limiar ({limiar} smells). Transitório = imposto de contexto "
        "pros agentes (lê status/progresso velho como vigente).",
        "",
        "> Diagnóstico (Nível 1) + rascunho (Nível 3). Rebaixar/reescrever é **decisão humana**"
        " (a skill não deleta nem reescreve sozinha).",
        "",
    ]
    for doc in sorted(candidatos, key=lambda d: len(candidatos[d]), reverse=True):
        smells = candidatos[doc]
        linhas.append(f"### `{doc}` — {len(smells)} smell(s)")
        for s in smells[:10]:
            linhas.append(f"- `{doc}:{s.line}` [{s.kind}] {s.excerpt}")
        if len(smells) > 10:
            linhas.append(f"- … +{len(smells) - 10} outros")
        linhas.append("")
    return "\n".join(linhas)


def now_date(now: datetime) -> date:
    """Helper: extrai a data de um ``datetime`` ciente (o tick passa ``now()``)."""
    return now.date()
