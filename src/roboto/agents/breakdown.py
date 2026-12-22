"""Breakdown de épico (refino): detectar épico + modelar/parsear sub-issues ESQUELETO.

Parte do CORAÇÃO do fleet (refino de issue). Determinístico onde dá: a DETECÇÃO de épico é
heurística de código — não decisão cega de LLM; o modelo só gera o conteúdo do breakdown, e o
destrinchar é confirmado na conversa. Cada sub-issue é um ESQUELETO (título + pontos + dependência
da anterior), refinada a fundo 1-a-1 depois. O encadeamento vira ``Depende de #N`` e pluga direto no
gate ``app/deps.py:blocked_by`` (issue dependente fica em WAITING até a anterior fechar).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from dataclasses import dataclass

from roboto.llm.decide import Decider

# --- detecção de épico (determinística) --------------------------------------------------------

# "épico"/"epico"/"epic" como PALAVRA (não "epicentro"); cobre acento e caixa.
_EPIC_WORD = re.compile(r"\b[eé]pico\b|\bepic\b", re.IGNORECASE)
# checkbox de critério/escopo: "- [ ]" ou "- [x]"
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]", re.MULTILINE)
# cabeçalhos que indicam MÚLTIPLOS cenários de teste/critério (sinal de amplitude)
_SCENARIO = re.compile(
    r"^\s*#{1,6}?\s*(teste\s*\d|cen[aá]rio|crit[eé]rio)", re.IGNORECASE | re.MULTILINE
)
# menção explícita a destrinchar
_BREAKDOWN_HINT = re.compile(r"breakdown|sub-?issue|sub-?tarefa|destrinch", re.IGNORECASE)
# marcador de FILHA de épico ("Parte do épico #N"): quem o tem é SUB-issue, não épico.
_CHILD_OF_EPIC = re.compile(r"parte do [eé]pico\s*#\d+", re.IGNORECASE)

_CHECKBOX_THRESHOLD = 8  # muitos critérios = provável amplitude de épico


def is_epic(title: str, body: str) -> bool:
    """Heurística determinística: esta issue é um ÉPICO que merece ser destrinchado?

    Sinal FORTE: "épico" como palavra no título → épico. Senão, soma sinais do corpo (palavra
    épico, muitos checkboxes, múltiplos cenários, menção a breakdown) e decide por ≥2 sinais.
    """
    if _EPIC_WORD.search(title or ""):
        return True
    body = body or ""
    # FILHA de um épico não é épico (sem duplo nível): o esqueleto do breakdown cita "Parte do épico
    # #N" E "Esqueleto do breakdown", disparando `_EPIC_WORD`+`_BREAKDOWN_HINT` e se auto-marcando
    # como épico. Quem declara um épico-pai é sub-issue, ponto final.
    if _CHILD_OF_EPIC.search(body):
        return False
    sinais = 0
    if _EPIC_WORD.search(body):
        sinais += 1
    if len(_CHECKBOX.findall(body)) >= _CHECKBOX_THRESHOLD:
        sinais += 1
    if len(_SCENARIO.findall(body)) >= 3:
        sinais += 1
    if _BREAKDOWN_HINT.search(body):
        sinais += 1
    return sinais >= 2


# --- dimensões de cobertura (determinísticas) --------------------------------------------------
# O destrinchamento precisa COBRIR as dimensões que o épico implica — não depender do motor
# lembrar. Mesma filosofia da régua ``needs_research``: sinal de código decide, não o LLM.

# épico ARQUITETURAL: embute decisão de arquitetura → exige pesquisa + ADR antes de codar.
_ARCH_SIGNAL = re.compile(
    r"\badr\b|duas\s+vis[õo]es|trade-?off|dur[aá]vel|idempot|exactly-?once|\bscheduler\b|"
    r"\bworker\b|concorr[êe]ncia|dono[ -]?[úu]nico|se\s+sobrep[õo]e\s+a\s+#",
    re.IGNORECASE,
)
# épico com USUÁRIO FINAL: a jornada/UI tem de ser entregável próprio (não diluir no backend).
_UX_SIGNAL = re.compile(
    r"\btela\b|\bui\b|\bux\b|\bpwa\b|notifica|\bpush\b|jornada|usu[aá]rio|jogador|inscri[çc]|"
    r"ranking|\bcopy\b|experi[êe]ncia|interface",
    re.IGNORECASE,
)


def is_architectural(title: str, body: str) -> bool:
    """O épico embute DECISÃO DE ARQUITETURA (pesquisa + ADR + garantias antes de codar)?"""
    return bool(_ARCH_SIGNAL.search(f"{title or ''}\n{body or ''}"))


def needs_ux(title: str, body: str) -> bool:
    """O épico tem USUÁRIO FINAL (então jornada/UI precisa ser sub-issue própria)?"""
    return bool(_UX_SIGNAL.search(f"{title or ''}\n{body or ''}"))


# --- gate de DECOMPONIBILIDADE (átomo × épico): destrinchar, ou NÃO mexer? ----------------------


@dataclass(frozen=True)
class DecomposeVerdict:
    decomposable: bool
    reason: str
    source: str  # "heuristica" | "jev"


async def is_decomposable(
    title: str, body: str, *, decider: Decider | None = None
) -> DecomposeVerdict:
    """Esta issue DEVE ser destrinchada, ou é um ÁTOMO (entregável único) que não se quebra?

    Determinismo primeiro: ``is_single_deliverable`` (spike/definição de confiança alta) é átomo — é
    o que faltava no épico #486 (spike de pesquisa de artefato único estilhaçado em 9 sub-issues).
    No borderline, escala pro Jev via ``assess_epic`` (conservador: só AFIRMA átomo quando o Jev diz
    não-épico com confiança). Nunca RETIRA o permitir já existente do propose (is_epic/oversized) —
    só ACRESCENTA a recusa de átomos confiantes. Import tardio p/ evitar o ciclo agents↔app.
    """
    from roboto.app.epic_signal import assess_epic
    from roboto.app.task_class import is_single_deliverable

    if is_single_deliverable(title, body):
        return DecomposeVerdict(
            False, "entregável único (spike/definição, confiança alta)", "heuristica"
        )
    verdict = await assess_epic(title, body, decider)  # Tier0 + Jev no ambíguo
    # Só HARD-BLOCK no sinal FORTE: o Jev convicto de que NÃO é épico. Heurística fraca ("small" ou
    # ambíguo-sem-Jev) NÃO bloqueia — o humano já pediu pra quebrar e o gate is_epic/oversized do
    # propose já filtrou; bloquear aí geraria falso-negativo em épico vagamente escrito.
    if not verdict.is_epic and verdict.source == "jev" and verdict.confidence >= 0.7:
        return DecomposeVerdict(False, verdict.reason or "entregável único (Jev)", "jev")
    return DecomposeVerdict(
        True, verdict.reason or "sinais de múltiplos entregáveis", verdict.source
    )


# classificadores de ITEM (título+pontos): usados pelo gate de cobertura e pelo seeding do corpo.
_RESEARCH_ITEM = re.compile(r"pesquis|discovery|boas?\s+pr[aá]ticas|refer[êe]ncia", re.IGNORECASE)
_ADR_ITEM = re.compile(r"\badr\b|arquitetura|duas\s+vis[õo]es|decis[ãa]o\s+arq", re.IGNORECASE)
_UX_ITEM = re.compile(
    r"\bui\b|\bux\b|tela|jornada|notifica|\bpwa\b|interface|experi[êe]ncia", re.IGNORECASE
)
_DOC_ITEM = re.compile(r"document|fluxo\s+e\s+regras|ponta\s+a\s+ponta", re.IGNORECASE)
_SCHEMA_ITEM = re.compile(
    r"schema|modelo\s+de\s+dados|migra[çc]|\bfeat\(db\)|adicionar\s+campo", re.IGNORECASE
)
_DURABLE_ITEM = re.compile(
    r"scheduler|worker|dur[aá]vel|idempot|exactly-?once|\bfila\b|\bjob\b", re.IGNORECASE
)


def _item_text(item: SubIssueSkeleton) -> str:
    return item.title + "\n" + "\n".join(item.points)


def _looks_overloaded(item: SubIssueSkeleton) -> bool:
    """Um item = uma responsabilidade. Título que enumera vários entregáveis (vírgulas/`+`) ou com
    pontos demais provavelmente funde concerns distintos (ex.: prazos + ranking + prêmio)."""
    return item.title.count(",") >= 2 or " + " in item.title or len(item.points) >= 6


def review_breakdown(title: str, body: str, breakdown: Breakdown) -> list[str]:
    """Gate DETERMINÍSTICO de cobertura (não-LLM): cruza o que o épico IMPLICA com o que as
    sub-issues entregam e devolve AVISOS para o humano. Não bloqueia — informa; a decisão é do
    humano no ``/apply``. Pega justamente o que some num destrinchamento (UX, pesquisa/ADR,
    doc relegada, itens inchados)."""
    items = breakdown.items
    warnings: list[str] = []

    def _has(rx: re.Pattern[str]) -> bool:
        return any(rx.search(_item_text(it)) for it in items)

    if is_architectural(title, body):
        if not _has(_RESEARCH_ITEM):
            warnings.append(
                "Épico arquitetural SEM sub-issue de PESQUISA (boas práticas/discovery) "
                "antes de codar."
            )
        if not _has(_ADR_ITEM):
            warnings.append(
                "Épico arquitetural SEM sub-issue de ARQUITETURA/ADR (ex.: duas visões → decisão)."
            )
    if needs_ux(title, body) and not _has(_UX_ITEM):
        warnings.append(
            "Épico com usuário final SEM sub-issue de UI/JORNADA — a experiência não pode "
            "diluir no backend."
        )
    if items and _DOC_ITEM.search(_item_text(items[-1])):
        warnings.append(
            "Documentação de fluxo/regras é o ÚLTIMO item — se o épico pede 'documentar antes de "
            "implementar', promova-a para logo após o ADR."
        )
    for it in items:
        if _looks_overloaded(it):
            warnings.append(
                f"Sub-issue possivelmente INCHADA (vários propósitos): “{it.title}”. "
                "Separe concerns."
            )
    return warnings


# --- modelo do esqueleto -----------------------------------------------------------------------


@dataclass(frozen=True)
class SubIssueSkeleton:
    """Uma sub-issue LEVE do breakdown: título + pontos a cobrir + de quem depende.

    Dependência em DOIS níveis (compat + DAG): ``depends_on_prev`` é o encadeamento simples (só o
    1º item é False); ``depends_on_index`` é a dependência NOMEADA — o índice 0-based de um item
    que PRECEDE este. Quando preenchido, vence o encadeamento simples e forma um DAG raso (em vez de
    uma fila), para não serializar trabalho paralelizável nem empurrar transversais pro fim.
    """

    title: str
    points: list[str]
    depends_on_prev: bool  # encadeamento simples: só o 1º item é False
    depends_on_index: int | None = None  # DAG: índice 0-based do item do qual depende (precede-o)
    # FAN-IN (DAG multi-pai): índices 0-based de TODOS os itens dos quais este depende. Vazio = usa
    # ``depends_on_index``/``depends_on_prev`` (1 pai). Preenchido = agregador que espera várias
    # frentes (ex.: "consolidar" depende de todas as pesquisas), não uma fila. O materializador
    # resolve para ``Depende de #a, #b, ...`` e o gate ``deps.blocked_by`` já lê múltiplos #N.
    depends_on_indices: tuple[int, ...] = ()


@dataclass(frozen=True)
class Breakdown:
    items: list[SubIssueSkeleton]


# formato que o motor emite (parseável, sem texto solto):
#   ITEM: <título>
#   - <ponto>
#   - <ponto>
#   DEPENDE: nenhuma | da anterior | #N   (opcional; default = depende do item anterior)
#   ITEM: <próximo>
_ITEM = re.compile(r"^\s*ITEM:\s*(.+?)\s*$", re.IGNORECASE)
_POINT = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
_DEPENDE = re.compile(r"^\s*DEPENDE:\s*(.+?)\s*$", re.IGNORECASE)
_NENHUMA = re.compile(r"nenhuma|none|nada|independente", re.IGNORECASE)
_DEP_NUM = re.compile(r"#?\s*(\d+)")  # "DEPENDE: #2" / "do item 2" -> índice nomeado (1-based)


def parse_breakdown(text: str) -> Breakdown:
    """Extrai os ITEM:/pontos. Resolve a dependência de cada item:
    - ``DEPENDE: nenhuma`` → independente;
    - ``DEPENDE: #N`` (ou "item N") → dependência NOMEADA do N-ésimo item (1-based), formando DAG;
    - ausente / "da anterior" → encadeia no item anterior (default conservador).
    Índice nomeado que não aponta para um item ANTERIOR válido é ignorado (cai no default).
    Tolerante a ruído entre itens."""
    items: list[SubIssueSkeleton] = []
    cur_title: str | None = None
    cur_points: list[str] = []
    cur_independent = False
    cur_dep_indices: list[int] = []  # 0-based, na ordem citada (vários ``#N, #M`` = fan-in)

    def flush() -> None:
        nonlocal cur_title, cur_points, cur_independent, cur_dep_indices
        if cur_title is not None:
            pos = len(items)  # índice 0-based deste item
            # só pais VÁLIDOS: índice que aponta p/ item ANTERIOR (dedup, ordem preservada).
            seen: set[int] = set()
            valid: list[int] = []
            for d in cur_dep_indices:
                if 0 <= d < pos and d not in seen:
                    seen.add(d)
                    valid.append(d)
            if len(valid) >= 2:  # fan-in NOMEADO: depende de vários — vence o encadeamento simples
                items.append(
                    SubIssueSkeleton(cur_title, cur_points, False, valid[0], tuple(valid))
                )
            elif len(valid) == 1:  # dependência NOMEADA de 1 item (DAG raso)
                named = valid[0]
                items.append(SubIssueSkeleton(cur_title, cur_points, named == pos - 1, named))
            else:  # sem dep válida: encadeia no anterior (default) ou independente
                depends_prev = pos > 0 and not cur_independent
                items.append(SubIssueSkeleton(cur_title, cur_points, depends_prev, None))
        cur_title, cur_points, cur_independent, cur_dep_indices = None, [], False, []

    for line in (text or "").splitlines():
        m_item = _ITEM.match(line)
        if m_item:
            flush()
            cur_title = m_item.group(1)
            continue
        if cur_title is None:
            continue
        m_dep = _DEPENDE.match(line)
        if m_dep:
            val = m_dep.group(1)
            if _NENHUMA.search(val):
                cur_independent, cur_dep_indices = True, []
            else:  # um ou vários "#N" → índices 1-based viram 0-based (fan-in se >1)
                cur_dep_indices = [int(n) - 1 for n in _DEP_NUM.findall(val)]
            continue
        m_pt = _POINT.match(line)
        if m_pt:
            cur_points.append(m_pt.group(1))
    flush()
    return Breakdown(items=items)


# --- normalização determinística da SAÍDA do breakdown (antes de materializar) ------------------


def _explicit_parents(item: SubIssueSkeleton, pos: int) -> list[int]:
    """Índices 0-based (na lista ORIGINAL) de quem este item depende — resolve o encadeamento
    implícito (``depends_on_prev`` → item anterior) para um índice explícito, unificando os 3 modos
    (fan-in nomeado, 1 pai nomeado, encadeamento) num só formato re-mapeável."""
    if item.depends_on_indices:
        return list(item.depends_on_indices)
    if item.depends_on_index is not None:
        return [item.depends_on_index]
    if item.depends_on_prev and pos > 0:
        return [pos - 1]
    return []


def _with_parents(item: SubIssueSkeleton, parents: list[int]) -> SubIssueSkeleton:
    """Reescreve as dependências do item com pais NOVOS (índices já re-mapeados), dedup/ordenados.
    ≥2 pais = fan-in; 1 pai = nomeado; 0 = independente. Usa sempre índice nomeado (não o flag
    ``depends_on_prev``), que o materializador resolve para ``Depende de #N``."""
    uniq = sorted(dict.fromkeys(p for p in parents if p >= 0))
    if len(uniq) >= 2:
        return SubIssueSkeleton(item.title, item.points, False, uniq[0], tuple(uniq))
    if len(uniq) == 1:
        return SubIssueSkeleton(item.title, item.points, False, uniq[0], ())
    return SubIssueSkeleton(item.title, item.points, False, None, ())


# CERIMÔNIA: passos de DoD do épico que NÃO são entregável próprio. Viram #N à toa (ex.: "fechar a
# issue" é uma issue que só fecha outra; "converter perguntas em issues" é recursão burocrática).
# Pertencem ao DoD do épico. Casa no TÍTULO, âncora no início (verbo-de-processo).
_CEREMONY = re.compile(
    r"^\s*(?:consolidar|revis[ao]r\s+o\s+registro|compilar\b|"
    r"converter\b[^\n]*\bem\s+(?:sub-?)?issues|"
    r"fechar\s+(?:a|o)\s+(?:issue|[ée]pico)|encerrar\s+(?:a|o)\s+(?:issue|[ée]pico))",
    re.IGNORECASE,
)


def strip_ceremony(breakdown: Breakdown) -> tuple[Breakdown, list[str]]:
    """Remove itens-cerimônia e re-mapeia as dependências dos sobreviventes (dep que apontava p/ um
    item removido cai para independente). Devolve o breakdown limpo + os títulos removidos."""
    items = breakdown.items
    kept = [i for i, it in enumerate(items) if not _CEREMONY.match(it.title or "")]
    removed = [items[i].title for i in range(len(items)) if i not in set(kept)]
    if not removed:
        return breakdown, []
    remap = {old: new for new, old in enumerate(kept)}
    out = [
        _with_parents(
            items[old], [remap[p] for p in _explicit_parents(items[old], old) if p in remap]
        )
        for old in kept
    ]
    return Breakdown(items=out), removed


# par "Pesquisar X" + "Implementar X" (micro-decomposição): a pesquisa por-faceta NÃO merece issue
# própria — é a fase 🔎 da própria impl. Casa pelo VERBO no início e compara o ASSUNTO (resto).
_RESEARCH_TITLE = re.compile(
    r"^\s*(?:pesquisar|investigar|levantar|estudar|explorar)\s+(.+)$", re.I
)
_IMPL_TITLE = re.compile(
    r"^\s*(?:implementar|criar|adicionar|desenvolver|escrever|construir|aplicar|ligar)\s+(.+)$",
    re.I,
)


def _subject(title: str) -> str:
    """Assunto do item = título sem o verbo-de-ação inicial (p/ parear pesquisa×impl). Minúsculo."""
    m = _RESEARCH_TITLE.match(title or "") or _IMPL_TITLE.match(title or "")
    return (m.group(1) if m else (title or "")).strip().lower()


def fold_research_pairs(breakdown: Breakdown) -> tuple[Breakdown, list[str]]:
    """Dobra ``Pesquisar X`` na ``Implementar X`` de mesmo assunto (anti micro-decomposição, #372):
    remove o item de pesquisa, joga seus pontos na impl (viram o bloco 🔎 via ``skeleton_body`` —
    o refino pesquisa ANTES de implementar) e re-mapeia as dependências. Conservador: só dobra a
    pesquisa que TEM uma impl do mesmo assunto; pesquisa/ADR transversal avulsa (sem impl-par) fica.
    Devolve o breakdown dobrado + os títulos de pesquisa absorvidos."""
    items = breakdown.items
    impl_of: dict[str, int] = {}
    for i, it in enumerate(items):
        if _IMPL_TITLE.match(it.title or ""):
            impl_of.setdefault(_subject(it.title), i)
    fold = {
        i: impl_of[_subject(it.title)]
        for i, it in enumerate(items)
        if _RESEARCH_TITLE.match(it.title or "")
        and _subject(it.title) in impl_of
        and impl_of[_subject(it.title)] != i
    }
    if not fold:
        return breakdown, []
    folded = [items[i].title for i in sorted(fold)]
    extra: dict[int, list[str]] = {}
    for research_i, impl_i in fold.items():
        extra.setdefault(impl_i, []).extend(items[research_i].points or [])
    kept = [i for i in range(len(items)) if i not in fold]
    remap = {old: new for new, old in enumerate(kept)}
    out = [
        _with_parents(
            dataclasses.replace(items[old], points=[*items[old].points, *extra.get(old, [])]),
            [remap[p] for p in _explicit_parents(items[old], old) if p in remap],
        )
        for old in kept
    ]
    return Breakdown(items=out), folded


# FASES DE DoD (não entregável próprio): contrato/validação/teste/documentação são FASES da fatia
# vertical — o "done" interno de uma entrega, não issues separadas. Quebrá-las serializa a feature
# (contrato→impl→validação→doc) e trava os dependentes (a cadeia de resgate #508→#513: 6 issues p/
# 1 feature, #513 esperando 5). A pesquisa (SWE-bench/vertical-slice) confirma: unidade = 1 fatia
# vertical num PR coerente; contrato/teste/doc são DoD interno. Casa por PALAVRA no título.
_DOD_PHASE = re.compile(
    r"valida(?:r|ç[ãa]o|cao)\s+funcional|validar\s+|definir\s+(?:o\s+)?(?:contrato|schema|"
    r"modelo\s+de\s+dados)|\bdocumenta(?:r|ç[ãa]o|cao)\b|registrar\s+(?:as\s+)?decis|"
    r"escrever\s+(?:os\s+)?testes|\btestar\b|atualizar\s+(?:a\s+)?document",
    re.IGNORECASE,
)


def _is_dod_phase(item: SubIssueSkeleton) -> bool:
    """O item é uma FASE de DoD (contrato/validação/teste/documentação) — não entregável próprio?"""
    return bool(_DOD_PHASE.search(item.title or ""))


def fold_dod_phases(breakdown: Breakdown) -> tuple[Breakdown, list[str]]:
    """Dobra FASES DE DoD (contrato/validação/teste/doc) na ENTREGA da fatia vertical — o princípio
    "1 unidade = 1 fatia vertical num PR" (vertical slice / SWE-bench). Os pontos da fase viram
    checkboxes de DoD na entrega; as dependências são re-mapeadas (dep que apontava p/ a fase passa
    a apontar p/ a entrega que a absorveu).

    GUARD (achado 4 da pesquisa: TIPO importa): fase da qual ≥2 itens dependem é FUNDAÇÃO
    COMPARTILHADA real (contrato de eventos usado por vários módulos) — fica como issue própria. E
    se TODOS os itens forem fase de DoD (nenhuma entrega), não dobra nada (não há onde absorver).
    Conservador: só dobra fase que tem uma ENTREGA-alvo clara. Devolve o breakdown + fases dobradas.
    """
    items = breakdown.items
    deliverable = [i for i, it in enumerate(items) if not _is_dod_phase(it)]
    if not deliverable:
        return breakdown, []  # tudo DoD → nada a absorver (não esvazia o breakdown)
    parents = {i: _explicit_parents(it, i) for i, it in enumerate(items)}
    children: dict[int, list[int]] = {}
    for i, ps in parents.items():
        for p in ps:
            children.setdefault(p, []).append(i)
    fold: dict[int, int] = {}  # fase → entrega-alvo (ambos índices originais)
    for i, it in enumerate(items):
        if not _is_dod_phase(it):
            continue
        if len(children.get(i, [])) >= 2:  # fundação compartilhada (hub) → não dobra
            continue
        # alvo: entrega que é PAI (fase segue a impl), senão FILHA (fase precede a impl), senão a
        # entrega mais próxima por índice.
        cand = [p for p in parents[i] if p in deliverable]
        cand += [c for c in children.get(i, []) if c in deliverable]
        if not cand:
            cand = sorted(deliverable, key=lambda d: abs(d - i))
        if cand:
            fold[i] = cand[0]
    if not fold:
        return breakdown, []
    folded_titles = [items[i].title for i in sorted(fold)]
    extra: dict[int, list[str]] = {}
    for phase_i, target_i in fold.items():  # pontos da fase viram DoD da entrega (rotulados)
        extra.setdefault(target_i, []).append(f"(DoD) {items[phase_i].title}")
        extra[target_i].extend(items[phase_i].points or [])
    kept = [i for i in range(len(items)) if i not in fold]
    remap = {old: new for new, old in enumerate(kept)}

    def _redirect(p: int) -> int:  # pai dobrado → entrega que o absorveu (sempre em kept)
        return fold.get(p, p)

    out = [
        _with_parents(
            dataclasses.replace(items[old], points=[*items[old].points, *extra.get(old, [])]),
            [
                remap[_redirect(p)]
                for p in _explicit_parents(items[old], old)
                if _redirect(p) in remap and _redirect(p) != old  # drop auto-laço pós-dobra
            ],
        )
        for old in kept
    ]
    return Breakdown(items=out), folded_titles


# frentes PARALELIZÁVEIS: pesquisa/discovery/documentação de facetas independentes (não sequência
# real de implementação, onde B pode precisar do artefato de A).
_PARALLEL_FACET = re.compile(
    r"pesquis|document|investig|analis|levant|mapear|catalog", re.IGNORECASE
)


def normalize_dependencies(breakdown: Breakdown) -> Breakdown:
    """Desfaz CADEIA LINEAR ESPÚRIA: quando o motor serializou (``A→B→C→…``) frentes de
    pesquisa/discovery (paralelizáveis), quebra a fila. Identifica a CORRIDA INICIAL de frentes
    paralelas e o resto (tail = agregador(es)): as frentes ficam independentes e o 1º do tail vira
    FAN-IN (depende de todas). Sem tail (tudo frente) → tudo paralelo, sem agregador. Conservador:
    só toca cadeia 100% linear com ≥2 frentes paralelas no início; implementação real fica OK."""
    items = breakdown.items
    if len(items) < 3:
        return breakdown
    linear = (not items[0].depends_on_prev) and all(
        it.depends_on_prev and it.depends_on_index is None and not it.depends_on_indices
        for it in items[1:]
    )
    if not linear:
        return breakdown
    n_facets = 0
    for it in items:  # corrida INICIAL de frentes paralelizáveis
        if not _PARALLEL_FACET.search(_item_text(it)):
            break
        n_facets += 1
    if n_facets < 2:
        return breakdown  # não há cadeia de frentes paralelas p/ desfazer
    new_facets = [SubIssueSkeleton(it.title, it.points, False, None, ()) for it in items[:n_facets]]
    tail = items[n_facets:]
    if not tail:  # tudo frente, sem agregador → tudo paralelo
        return Breakdown(items=new_facets)
    agg = _with_parents(tail[0], list(range(n_facets)))  # agregador espera TODAS as frentes
    return Breakdown(items=[*new_facets, agg, *tail[1:]])  # resto do tail mantém seu encadeamento


@dataclass(frozen=True)
class PipelineResult:
    """Saída da pipeline determinística de right-sizing do breakdown: o breakdown JÁ limpo +
    os detalhes de cada passo (p/ warnings/veredito no cockpit)."""

    breakdown: Breakdown
    removed_ceremony: list[str]
    folded_research: list[str]
    folded_dod: list[str]
    normalized: bool


def run_breakdown_pipeline(breakdown: Breakdown) -> PipelineResult:
    """Aplica a pipeline determinística de right-sizing em ORDEM (a mesma nos dois callsites:
    preview do cockpit e ▶ auto-breakdown): tira cerimônia → dobra ``Pesquisar X`` na impl (🔎) →
    fases de DoD (contrato/validação/teste/doc) na entrega (vertical slice) → desfaz cadeia linear
    espúria (fan-in). A ordem importa: cerimônia no fim confundiria o fan-in. Ponto ÚNICO de
    verdade — o ▶ auto-breakdown materializava o breakdown CRU (super-granular) por pular isto."""
    stripped, removed = strip_ceremony(breakdown)
    folded_bd, folded = fold_research_pairs(stripped)
    dod_bd, dod_folded = fold_dod_phases(folded_bd)
    final = normalize_dependencies(dod_bd)
    return PipelineResult(
        breakdown=final,
        removed_ceremony=removed,
        folded_research=folded,
        folded_dod=dod_folded,
        normalized=final is not dod_bd,
    )


@dataclass(frozen=True)
class BreakdownVerdict:
    """Veredito ESTRUTURADO do gate pré-apply: CONCATENA os sinais determinísticos (átomo,
    cerimônia, cadeia espúria, cobertura) + Jev (via ``DecomposeVerdict.source``) num só parecer."""

    status: str  # "ok" | "warn" | "block"
    reasons: list[str]


def breakdown_verdict(
    *,
    atom: DecomposeVerdict | None,
    items_left: int,
    removed_ceremony: list[str],
    normalized: bool,
    warnings: list[str],
) -> BreakdownVerdict:
    """Compõe o veredito. ``block`` = não materializa (átomo, ou só sobrou cerimônia). ``warn`` =
    cria, mas com ressalvas (cerimônia absorvida, fan-in aplicado, gaps de cobertura)."""
    if atom is not None and not atom.decomposable:
        return BreakdownVerdict("block", [f"átomo não-decomponível ({atom.source}): {atom.reason}"])
    if items_left == 0:
        return BreakdownVerdict(
            "block", ["nada a criar: só restaram passos de cerimônia (DoD do épico)"]
        )
    reasons: list[str] = []
    if removed_ceremony:
        reasons.append("cerimônia absorvida no DoD do épico: " + ", ".join(removed_ceremony))
    if normalized:
        reasons.append("cadeia linear espúria reclassificada como fan-in (frentes paralelizáveis)")
    reasons.extend(warnings)
    return BreakdownVerdict("warn" if reasons else "ok", reasons)


_RESEARCH_HEADER = "## 🔎 Pesquisa (fazer ANTES de propor — use a busca web; CITE as URLs)"
_RESEARCH_VERB = re.compile(
    r"^(pesquisar|investigar|levantar|escolher\s+entre|comparar|avaliar)\s+", re.IGNORECASE
)

# blocos-semente auto-injetados por DIMENSÃO da sub-issue (espelham o bloco de pesquisa): tornam a
# cobertura ESTRUTURAL, não dependente do motor lembrar. O refino a fundo desenrola cada checkbox.
_UX_SEED = (
    "## 🎭 Jornada & UI (cobrir a experiência vivida, não só a lógica)\n"
    "- [ ] Telas/estados de cada passo (espera, ação, resultado, avanço/saída, encerramento)\n"
    "- [ ] Notificações: catálogo de eventos + copy + deep-link + tela-destino + permissão\n"
    "- [ ] Transparência de regra ao usuário (por que este resultado/estado)"
)
_SCHEMA_SEED = (
    "## 🗄️ Migração (obrigatório p/ mudança de schema)\n"
    "- [ ] Migração reversível\n"
    "- [ ] Backfill dos registros legados\n"
    "- [ ] Defaults para linhas existentes"
)
_GUARANTEES_SEED = (
    "## 🔒 Garantias transversais (durabilidade)\n"
    "- [ ] Idempotência / exactly-once nas transições (chave por ação; compare-and-set no estado)\n"
    "- [ ] Ownership/lock da região crítica\n"
    "- [ ] Teste de crash/restart/replay"
)
# DoD / readiness: issue PRONTA (resultado + onde mexer + aceite + teste + conformidade) mergeia
# muito mais (pesquisa right-sizing: 77% vs 46%). Semente ESTRUTURAL p/ o refino preencher — a
# prontidão não depende do motor lembrar. Casa com a escada de severidade do review (dimensões).
_READINESS_SEED = (
    "## ✅ Definition of Done (preencher no refino — issue pronta mergeia muito mais)\n"
    "- [ ] Resultado esperado: o \"done\" observável (o que passa a funcionar)\n"
    "- [ ] Arquivos/funções prováveis a tocar (onde mora a mudança)\n"
    "- [ ] Critérios de aceite verificáveis\n"
    "- [ ] Exige teste? (sim → qual caso/borda cobre; não → por quê)\n"
    "- [ ] Conformidade: segue o padrão/estrutura do repo (lint/format verde, sem quebrar o resto)"
)


def _research_seed_queries(points: list[str], is_research: Callable[[str, str], bool]) -> list[str]:
    """Pontos que sinalizam pesquisa viram queries-semente (tira o verbo de comando)."""
    out: list[str] = []
    for p in points:
        if is_research("", p):
            out.append(_RESEARCH_VERB.sub("", p).strip() or p)
    return out


def skeleton_body(
    item: SubIssueSkeleton, dep_number: int | None, *, dep_numbers: tuple[int, ...] = ()
) -> str:
    """Corpo da sub-issue ESQUELETO. ``dep_number`` é o NÚMERO real da issue da qual esta depende
    (já resolvido pelo materializador, seja encadeamento simples ou DAG); se dado, vira
    ``Depende de #N`` e casa com o gate (app/deps.py), segurando a issue em WAITING até a anterior
    fechar. Marca que ainda falta refino 1-a-1 (DoR).

    Pesquisa NÃO é obrigatória: só semeia o bloco ``🔎 Pesquisa`` quando a sub-issue é de DECISÃO
    que depende de validação externa (mesma régua conservadora de
    ``app/web_research.needs_research`` — convenção/boas-práticas/trade-off, não todo "pesquisar").
    Além dela, blocos por DIMENSÃO da sub-issue são auto-injetados (UX/jornada, migração de schema,
    garantias de durabilidade) — a cobertura vira estrutural, não dependente do motor lembrar. O
    bloco de DoD/readiness (resultado+arquivos+aceite+teste+conformidade) é SEMPRE semeado: issue
    pronta mergeia muito mais (pesquisa right-sizing). Import lazy p/ evitar o ciclo agents↔app.
    """
    from roboto.app.web_research import needs_research

    parts = ["## Pontos a cobrir"]
    if item.points:
        parts.extend(f"- {p}" for p in item.points)
    else:
        parts.append("- (a detalhar)")
    if needs_research(item.title, "\n".join(item.points)):
        block = [_RESEARCH_HEADER]
        for i, q in enumerate(_research_seed_queries(item.points, needs_research), 1):
            block.append(f"{i}. {q}")
        parts.append("\n" + "\n".join(block))
    text = _item_text(item)
    if _UX_ITEM.search(text):
        parts.append("\n" + _UX_SEED)
    if _SCHEMA_ITEM.search(text):
        parts.append("\n" + _SCHEMA_SEED)
    if _DURABLE_ITEM.search(text):
        parts.append("\n" + _GUARANTEES_SEED)
    parts.append("\n" + _READINESS_SEED)  # DoD sempre: prontidão estrutural (maior ganho de merge)
    if dep_numbers:  # fan-in: depende de várias frentes → "Depende de #a, #b" (blocked_by lê todos)
        parts.append("\nDepende de " + ", ".join(f"#{n}" for n in dep_numbers))
    elif dep_number is not None:
        parts.append(f"\nDepende de #{dep_number}")
    parts.append("\n> Esqueleto do breakdown — refinar a fundo (DoR) antes de implementar.")
    return "\n".join(parts)
