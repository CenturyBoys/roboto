"""Review de FECHAMENTO de épico (trilha D/O): quando um épico teve TODAS as sub-issues fechadas,
um review valida se a META foi cumprida PONTA A PONTA — não basta cada peça ter saído; o objetivo
TRANSVERSAL (integração coerente, docs end-to-end, travas/regras) tem de existir. Então POSTA um
comentário de conclusão no épico. NÃO fecha o épico (gate humano, como o merge). Idempotente: marca
o comentário (não re-posta). Filhas = o comentário-índice do breakdown (``- [ ] #N — título``) E
quem declara ``Parte do épico #N`` no corpo (mesmo conjunto do driver) — isto inclui os PRÓPRIOS
follow-ups que este tick cria, sem o quê o guard de "filha aberta" não os via e re-criava follow-up
a cada tick (spam).

Puro/injetável (tick recebe github + gateway fakes no teste): decisão testável sem rede/LLM vivo."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from roboto.agents.breakdown import is_epic
from roboto.app.issue_graph import epic_parents
from roboto.issues.port import Issue, IssueId
from roboto.llm.port import ChatMessage
from roboto.orchestrator.model import Error
from roboto.result import Ok, Result

# marca HTML (invisível no GitHub) no comentário de conclusão → idempotência (não re-posta).
CONCLUSION_MARKER = "<!-- roboto:epico-conclusao -->"
# marca no comentário que ACOMPANHA a criação de um follow-up → o tick CONTA quantos já criou
# (circuit-breaker determinístico: o LLM-juiz quase sempre acha "alguma" lacuna; sem um teto, o
# épico entra em loop — follow-up → fecha → re-avalia → acha mais → follow-up… ver #77: 14 em 11h).
FOLLOWUP_MARKER = "<!-- roboto:epico-followup -->"
# marca da ESCALADA (não-convergência): após o teto, posta UMA vez e para de criar (gate humano).
ESCALATION_MARKER = "<!-- roboto:epico-nao-converge -->"
# teto default de follow-ups de fechamento por épico antes de escalar pro humano (configurável).
MAX_CLOSING_FOLLOWUPS = 2

# linha do índice de filhas que o breakdown posta no épico: "- [ ] #289 — Implementar o avanço…".
_INDEX_RE = re.compile(r"-\s*\[.?\]\s*#(\d+)\s*[—–-]\s*(.+?)\s*$", re.MULTILINE)

_SYSTEM = (
    "Você é revisor de ÉPICOS. Recebe o OBJETIVO/DoD de um épico e as sub-issues ENTREGUES (todas "
    "FECHADAS). Avalie se a meta foi cumprida PONTA A PONTA — não basta cada peça ter saído; "
    "cheque o objetivo TRANSVERSAL: integração coerente entre as partes, docs/fluxo end-to-end, "
    "regras e travas explícitas (se o DoD pede). Seja honesto; faltou algo, aponte p/ follow-up.\n"
    "Responda EXATAMENTE neste formato (em português):\n"
    "VEREDITO: completo|incompleto\n"
    "RESUMO: <2 a 4 linhas do que o épico entregou como um todo>\n"
    "LACUNAS:\n"
    "- <cada lacuna que mereça follow-up; se não houver, escreva 'nenhuma'>"
)


@dataclass(frozen=True)
class EpicConclusion:
    completo: bool
    resumo: str
    lacunas: list[str] = field(default_factory=list)


def extract_children(comments: Iterable[str]) -> list[tuple[int, str]]:
    """Filhas do épico a partir do comentário-índice do breakdown (``- [ ] #N — título``). Dedup por
    número (mantém o 1º título visto). Vazio = épico nunca destrinchado → o tick NÃO conclui."""
    seen: dict[int, str] = {}
    for c in comments:
        for m in _INDEX_RE.finditer(c or ""):
            n = int(m.group(1))
            if n not in seen:
                seen[n] = m.group(2).strip()
    return [(n, seen[n]) for n in sorted(seen)]


def build_messages(
    epic_title: str, epic_body: str, children: list[tuple[int, str]]
) -> list[ChatMessage]:
    entregues = "\n".join(f"- #{n} — {t}" for n, t in children)
    user = (
        f"ÉPICO: {epic_title}\n\n"
        f"OBJETIVO / DoD (corpo do épico):\n{epic_body}\n\n"
        f"SUB-ISSUES ENTREGUES (todas fechadas, {len(children)}):\n{entregues}\n\n"
        "Avalie a conclusão do épico como um TODO."
    )
    return [ChatMessage(role="system", content=_SYSTEM), ChatMessage(role="user", content=user)]


def parse_conclusion(text: str) -> EpicConclusion:
    """Parse robusto de VEREDITO/RESUMO/LACUNAS. Default conservador: sem 'completo' explícito →
    incompleto (não declara pronto por engano)."""
    completo = False
    resumo = ""
    lacunas: list[str] = []
    bloco_lacunas = False
    for raw in text.splitlines():
        ln = raw.strip()
        low = ln.lower()
        if low.startswith("veredito:"):
            vered = low.split(":", 1)[1].strip()
            completo = "comple" in vered and "incomple" not in vered  # "incompleto" não conta
            bloco_lacunas = False
        elif low.startswith("resumo:"):
            resumo = ln.split(":", 1)[1].strip()
            bloco_lacunas = False
        elif low.startswith("lacunas"):
            bloco_lacunas = True
        elif bloco_lacunas and ln.startswith("-"):
            item = ln.lstrip("-").strip()
            if item and item.lower() not in ("nenhuma", "nenhuma.", "none"):
                lacunas.append(item)
    return EpicConclusion(completo=completo, resumo=resumo, lacunas=lacunas)


def format_comment(
    conc: EpicConclusion, children: list[tuple[int, str]], *, autoclose: bool, marker: bool = True
) -> str:
    emoji = "✅" if conc.completo else "⚠️"
    nums = ", ".join(f"#{n}" for n, _ in children)
    partes = []
    if marker:
        partes.append(CONCLUSION_MARKER)
    partes += [
        f"## {emoji} Review de fechamento do épico",
        f"**Veredito:** {'completo' if conc.completo else 'incompleto'} · "
        f"**{len(children)}** sub-issues fechadas ({nums})",
    ]
    if conc.resumo:
        partes.append(conc.resumo)
    if conc.lacunas:
        partes.append("### Lacunas p/ follow-up")
        partes.append("\n".join(f"- {x}" for x in conc.lacunas))
    # rodapé reflete o que o fleet FEZ (fechou / abriu follow-up / só parecer)
    if conc.completo and not conc.lacunas and autoclose:
        rodape = "**Fechei o épico** (meta validada, 0 lacunas). Os PRs de código já foram seus."
    elif autoclose:
        rodape = "Abri uma issue de **follow-up** com as lacunas — o driver continua; épico aberto."
    else:
        rodape = "**O fechamento do épico é seu** (gate humano) — este é só o parecer de conclusão."
    partes.append("---\n_Validação automática do fleet. " + rodape + "_")
    return "\n\n".join(partes)


def format_nonconvergence(epic: int, prior_followups: int, lacunas: list[str]) -> str:
    """Comentário de ESCALADA quando o épico não converge após o teto de follow-ups: o fleet PARA
    de criar e devolve a decisão ao humano (circuit-breaker). Idempotente via ESCALATION_MARKER."""
    itens = "\n".join(f"- {x}" for x in lacunas) or "- (ver pareceres anteriores)"
    return "\n\n".join([
        ESCALATION_MARKER,
        "## 🛑 Fechamento do épico não convergiu — decisão humana",
        f"O review de fechamento já gerou **{prior_followups} follow-ups** e o juiz ainda aponta "
        "lacunas. Isso costuma ser re-litígio do mesmo trabalho (o LLM quase sempre acha 'algo'). "
        "Para evitar loop, **parei de criar follow-ups automaticamente**.",
        "### Lacunas do último parecer",
        itens,
        "---\n_Decida você: feche o épico se a meta está cumprida, ou abra manualmente a issue "
        "da lacuna REAL que faltar. O fleet não cria mais follow-up de fechamento aqui._",
    ])


def followup_body(epic: int, lacunas: list[str]) -> str:
    """Corpo da issue de follow-up (filha do épico → o driver pega). Lista as lacunas do review."""
    itens = "\n".join(f"- {x}" for x in lacunas) or "- (ver parecer de fechamento no épico)"
    return (
        f"Lacunas apontadas no **review de fechamento** do épico:\n\n{itens}\n\n"
        f"Parte do épico #{epic}."
    )


class EpicClosingGithub(Protocol):
    # porta de issue (Trilha P): o review de fechamento lê as abertas (c/ corpo), os comentários do
    # épico (índice de filhas + marcadores), comenta o parecer, fecha ou abre follow-up — por id.
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]: ...
    async def get_comments(self, id: IssueId) -> Result[list[str], Error]: ...
    async def comment(self, id: IssueId, body: str) -> Result[None, Error]: ...
    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]: ...
    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[Any, Error]: ...


async def act_on_verdict(
    github: EpicClosingGithub, repo: str, epic: int, conc: EpicConclusion,
    children: list[tuple[int, str]], comments: list[str], *,
    autoclose: bool, max_followups: int = MAX_CLOSING_FOLLOWUPS,
) -> str:
    """Age sobre o VEREDITO do review (que agora vem do MOTOR lendo o código): posta o parecer e,
    com autoclose, fecha (completo+0 lacunas) ou abre follow-up (com marcador p/ o circuit-breaker)
    ou ESCALA se já estourou o teto. Devolve ('fechado'|'follow-up'|'parecer'|'escala-humano').
    """
    cria_followup = autoclose and not (conc.completo and not conc.lacunas)
    # CIRCUIT-BREAKER (backstop): conta follow-ups já criados pelo marcador invisível.
    prior = sum(1 for c in comments if FOLLOWUP_MARKER in c)
    epic_id = IssueId.github(repo, epic)
    if cria_followup and prior >= max_followups:
        if not any(ESCALATION_MARKER in c for c in comments):
            await github.comment(epic_id, format_nonconvergence(epic, prior, conc.lacunas))
        return "escala-humano"
    body = format_comment(conc, children, autoclose=autoclose, marker=not autoclose)
    if cria_followup:
        body = body + "\n\n" + FOLLOWUP_MARKER  # marca p/ o próximo trigger contar
    if not isinstance(await github.comment(epic_id, body), Ok):
        return "erro"
    if autoclose and conc.completo and not conc.lacunas:
        await github.set_issue_state(epic_id, "closed")  # meta OK (verificada no código) → FECHA
        return "fechado"
    if autoclose:
        # título SEM "épico"/"epic" (senão o is_epic dispara pelo título e o follow-up vira épico).
        await github.create_issue(
            repo, f"Follow-up de fechamento do #{epic}: lacunas", followup_body(epic, conc.lacunas)
        )
        return "follow-up"
    return "parecer"


async def process_epic_closing_tick(
    github: EpicClosingGithub, store: object, *,
    tenant: str, repos: Iterable[str], now: datetime,
    autoclose: bool = False, max_followups: int = MAX_CLOSING_FOLLOWUPS,
) -> list[tuple[int, str]]:
    """TRIGGER (determinístico) do review de fechamento: para cada épico ABERTO cujas filhas TODAS
    fecharam, ENFILEIRA um run ``agent='epic-review'`` — que o motor processa LENDO O CÓDIGO do repo
    (fim do juiz cego que avaliava só pelos títulos e inventava lacunas, loopando #77). Idempotente
    pelo CONJUNTO de filhas entregues (re-avalia só quando muda). Circuit-breaker: no teto,
    follow-ups → ESCALA pro humano (não enfileira mais). Devolve [(épico, ação)] p/ log."""
    from roboto.orchestrator.model import GithubEvent  # local: evita acoplar o import no topo

    acoes: list[tuple[int, str]] = []
    for repo in repos:
        listed = await github.list_open_issues_full(repo, limit=100)
        if not isinstance(listed, Ok):
            continue
        opens = listed.value
        open_nums = {i.id.number for i in opens}
        for issue in opens:
            en, et, eb = issue.id.number, issue.title, issue.body
            if not is_epic(et, eb):
                continue
            got = await github.get_comments(issue.id)
            if not isinstance(got, Ok):
                continue
            comments = got.value
            children = extract_children(comments)
            if not children:
                continue  # épico sem índice de filhas → não conclui
            # Guard de "filha aberta" (inclui os follow-ups, que declaram "Parte do épico #N" no
            # corpo mas não no índice): ainda há filha aberta → épico não terminou (#538 spam)
            body_children = {i.id.number for i in opens if en in epic_parents(i.body)}
            child_nums = {cn for cn, _ in children} | body_children
            if any(cn in open_nums for cn in child_nums):
                continue
            # CIRCUIT-BREAKER: estourou o teto de follow-ups → escala (não enfileira novo review).
            prior = sum(1 for c in comments if FOLLOWUP_MARKER in c)
            if autoclose and prior >= max_followups:
                if not any(ESCALATION_MARKER in c for c in comments):
                    await github.comment(issue.id, format_nonconvergence(en, prior, []))
                acoes.append((en, "escala-humano"))
                continue
            # já emitiu parecer p/ ESTE estado? o marker idempotente evita re-enfileirar.
            if not autoclose and any(CONCLUSION_MARKER in c for c in comments):
                continue
            # ENFILEIRA o review ENGINE-SCOPED (idempotente pelo conjunto de filhas entregues).
            key = f"epic-review:{repo}:{en}:" + "-".join(str(n) for n in sorted(child_nums))
            ev = GithubEvent(
                tenant=tenant, repo=repo, issue_id=str(en), agent="epic-review", idempotency_key=key
            )
            _run, created = await store.insert_run_if_absent(ev, now)  # type: ignore[attr-defined]
            if created:
                acoes.append((en, "review-enfileirado"))
    return acoes
