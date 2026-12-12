"""Review de fechamento de épico: trigger enfileira o review engine-scoped + act_on_verdict age."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.epic_closing import (
    CONCLUSION_MARKER,
    ESCALATION_MARKER,
    FOLLOWUP_MARKER,
    EpicConclusion,
    act_on_verdict,
    extract_children,
    format_comment,
    parse_conclusion,
    process_epic_closing_tick,
)
from roboto.issues.port import Issue, IssueId
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok, Result

_T = datetime(2026, 12, 11, tzinfo=UTC)

_INDEX = (
    "Breakdown criado (sub-issues):\n"
    "- [ ] #280 — Decidir ADR\n"
    "- [x] #289 — Implementar o avanço de fases\n"
    "- [ ] #292 — Finalização do torneio\n"
)
_EPIC_BODY = "## 🎯 Objetivo\nCompletar o torneio ponta a ponta, com docs."


def test_extract_children_do_indice() -> None:
    assert extract_children([_INDEX]) == [
        (280, "Decidir ADR"),
        (289, "Implementar o avanço de fases"),
        (292, "Finalização do torneio"),
    ]
    assert extract_children(["sem índice aqui"]) == []


def test_parse_conclusion_completo_e_lacunas() -> None:
    c = parse_conclusion("VEREDITO: completo\nRESUMO: entregou tudo\nLACUNAS:\n- nenhuma")
    assert c.completo is True and c.resumo == "entregou tudo" and c.lacunas == []
    c2 = parse_conclusion("VEREDITO: incompleto\nRESUMO: faltou doc\nLACUNAS:\n- doc end-to-end")
    assert c2.completo is False and c2.lacunas == ["doc end-to-end"]
    assert parse_conclusion("qualquer coisa").completo is False


def test_format_comment_marker_e_rodape() -> None:
    b1 = format_comment(EpicConclusion(True, "ok", []), [(280, "x"), (289, "y")], autoclose=False)
    assert CONCLUSION_MARKER in b1 and "✅" in b1 and "#280, #289" in b1
    assert "fechamento do épico é seu" in b1
    b2 = format_comment(EpicConclusion(True, "ok", []), [(280, "x")], autoclose=True, marker=False)
    assert CONCLUSION_MARKER not in b2 and "Fechei o épico" in b2
    conc = EpicConclusion(False, "x", ["doc"])
    b3 = format_comment(conc, [(280, "x")], autoclose=True, marker=False)
    assert "follow-up" in b3.lower()


# ---- github fake (trigger + act) ---------------------------------------------------------------


class _FakeGithub:
    """Fake da porta IssueProvider. ``opens`` = tuplas (nº, título, corpo, labels, state)."""

    def __init__(self, opens: list[tuple], comments: dict[int, list[str]]) -> None:
        self._opens = opens
        self._comments = comments
        self.posted: list[tuple[int, str]] = []
        self.closed: list[int] = []
        self.created: list[tuple[str, str]] = []

    async def list_open_issues_full(self, workspace: str, *, limit: int = 50):  # noqa: ANN201
        return Ok([
            Issue(id=IssueId.github(workspace, n), title=t, body=b, state=st, labels=lb)
            for (n, t, b, lb, st) in self._opens
        ])

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        return Ok(self._comments.get(id.number, []))

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        self.posted.append((id.number, body))
        return Ok(None)

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        if state == "closed":
            self.closed.append(id.number)
        return Ok(None)

    async def create_issue(self, workspace: str, title: str, body: str) -> Result[object, Error]:
        self.created.append((title, body))
        return Ok(None)


_EPIC_ROW = (73, "Épico: Torneio", _EPIC_BODY, ["epic"], "open")


# ---- TRIGGER (enfileira o review engine-scoped) ------------------------------------------------


async def _correct_runs(store: InMemoryStore, repo: str) -> list:
    return [r for r in await store.list_runs("acme", 50) if r.agent == "epic-review"]


async def test_trigger_enfileira_review_quando_filhas_fecharam() -> None:
    # todas as filhas fechadas → enfileira UM run epic-review (o motor lê o código depois).
    store = InMemoryStore()
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    out = await process_epic_closing_tick(gh, store, tenant="acme", repos=["acme/app"], now=_T)
    assert out == [(73, "review-enfileirado")]
    runs = await _correct_runs(store, "acme/app")
    assert len(runs) == 1 and runs[0].issue_id == "73"


async def test_trigger_idempotente_mesmo_conjunto_de_filhas() -> None:
    # 2ª passada com o MESMO conjunto de filhas → NÃO re-enfileira (idempotência pela chave).
    store = InMemoryStore()
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    await process_epic_closing_tick(gh, store, tenant="acme", repos=["acme/app"], now=_T)
    out2 = await process_epic_closing_tick(gh, store, tenant="acme", repos=["acme/app"], now=_T)
    assert out2 == []  # já enfileirado p/ este estado
    assert len(await _correct_runs(store, "acme/app")) == 1


async def test_trigger_pula_se_ha_filha_aberta() -> None:
    # #292 ainda ABERTA → épico não terminou → não enfileira.
    opens = [_EPIC_ROW, (292, "Finalização", "Parte do épico #73.", [], "open")]
    store = InMemoryStore()
    gh = _FakeGithub(opens, {73: [_INDEX]})
    out = await process_epic_closing_tick(gh, store, tenant="acme", repos=["acme/app"], now=_T)
    assert out == [] and await _correct_runs(store, "acme/app") == []


async def test_trigger_circuit_breaker_escala_no_teto() -> None:
    # CIRCUIT-BREAKER: 2 follow-ups já criados (2 marcadores) + autoclose + max=2 → ESCALA, não
    # enfileira novo review. Fim do loop (#77).
    store = InMemoryStore()
    comments = [_INDEX, f"c1 {FOLLOWUP_MARKER}", f"c2 {FOLLOWUP_MARKER}"]
    gh = _FakeGithub([_EPIC_ROW], {73: comments})
    out = await process_epic_closing_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=_T, autoclose=True, max_followups=2
    )
    assert out == [(73, "escala-humano")]
    assert await _correct_runs(store, "acme/app") == []  # não enfileirou review
    assert ESCALATION_MARKER in gh.posted[0][1] and "decisão humana" in gh.posted[0][1].lower()


async def test_trigger_pula_epico_sem_indice() -> None:
    store = InMemoryStore()
    gh = _FakeGithub([_EPIC_ROW], {73: ["bla bla"]})
    out = await process_epic_closing_tick(gh, store, tenant="acme", repos=["acme/app"], now=_T)
    assert out == [] and await _correct_runs(store, "acme/app") == []


# ---- act_on_verdict (age sobre o veredito que veio do MOTOR lendo o código) --------------------

_CHILDREN = [(280, "x"), (289, "y")]


async def test_act_so_parecer_sem_autoclose() -> None:
    gh = _FakeGithub([], {})
    conc = EpicConclusion(True, "entregue", [])
    acao = await act_on_verdict(gh, "acme/app", 73, conc, _CHILDREN, [], autoclose=False)
    assert acao == "parecer"
    assert len(gh.posted) == 1 and CONCLUSION_MARKER in gh.posted[0][1]
    assert gh.closed == [] and gh.created == []


async def test_act_autoclose_fecha_quando_completo() -> None:
    gh = _FakeGithub([], {})
    conc = EpicConclusion(True, "entregue", [])  # completo + 0 lacunas (verificado no código)
    acao = await act_on_verdict(gh, "acme/app", 73, conc, _CHILDREN, [], autoclose=True)
    assert acao == "fechado" and gh.closed == [73] and gh.created == []


async def test_act_autoclose_abre_followup_quando_lacuna() -> None:
    gh = _FakeGithub([], {})
    conc = EpicConclusion(False, "x", ["doc end-to-end"])
    acao = await act_on_verdict(gh, "acme/app", 73, conc, _CHILDREN, [], autoclose=True)
    assert acao == "follow-up" and len(gh.created) == 1
    titulo, corpo = gh.created[0]
    assert "#73" in titulo and "doc end-to-end" in corpo and "Parte do épico #73" in corpo
    assert FOLLOWUP_MARKER in gh.posted[0][1]  # marca p/ o circuit-breaker contar
    from roboto.agents.breakdown import is_epic

    assert not is_epic(titulo, corpo)  # título sem "épico" (senão vira épico e cascata)


async def test_act_circuit_breaker_escala_no_teto() -> None:
    gh = _FakeGithub([], {})
    conc = EpicConclusion(False, "x", ["mesma lacuna"])
    comments = [f"c1 {FOLLOWUP_MARKER}", f"c2 {FOLLOWUP_MARKER}"]  # 2 já criados
    acao = await act_on_verdict(
        gh, "acme/app", 73, conc, _CHILDREN, comments, autoclose=True, max_followups=2
    )
    assert acao == "escala-humano" and gh.created == []
    assert ESCALATION_MARKER in gh.posted[0][1]
