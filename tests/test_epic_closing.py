"""Review de fechamento de épico: enumera filhas pelo índice, valida a meta, posta parecer (1x)."""

from __future__ import annotations

from roboto.app.epic_closing import (
    CONCLUSION_MARKER,
    EpicConclusion,
    extract_children,
    format_comment,
    parse_conclusion,
    process_epic_closing_tick,
)
from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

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
    # sem veredito explícito → conservador (incompleto)
    assert parse_conclusion("qualquer coisa").completo is False


def test_format_comment_marker_e_rodape() -> None:
    # só-parecer (autoclose=False): tem marker + rodapé de gate humano
    b1 = format_comment(EpicConclusion(True, "ok", []), [(280, "x"), (289, "y")], autoclose=False)
    assert CONCLUSION_MARKER in b1 and "✅" in b1 and "#280, #289" in b1
    assert "fechamento do épico é seu" in b1
    # autoclose + completo → rodapé diz que FECHOU, sem marker
    b2 = format_comment(EpicConclusion(True, "ok", []), [(280, "x")], autoclose=True, marker=False)
    assert CONCLUSION_MARKER not in b2 and "Fechei o épico" in b2
    # autoclose + lacuna → rodapé diz follow-up
    conc = EpicConclusion(False, "x", ["doc"])
    b3 = format_comment(conc, [(280, "x")], autoclose=True, marker=False)
    assert "follow-up" in b3.lower()


# ---- tick --------------------------------------------------------------------------------------

_CONC = Completion(text="VEREDITO: completo\nRESUMO: entregue\nLACUNAS:\n- nenhuma", model="judge")


class _FakeGateway:
    def __init__(self, comp: Completion | None = _CONC) -> None:
        self.calls = 0
        self._comp = comp

    async def complete(
        self, messages: list[ChatMessage], tier: Tier
    ) -> Result[Completion, Error]:
        self.calls += 1
        return Ok(self._comp) if self._comp else Err(Error("llm", "falhou"))


class _FakeGithub:
    def __init__(self, opens: list[tuple], comments: dict[int, list[str]]) -> None:
        self._opens = opens
        self._comments = comments
        self.posted: list[tuple[int, str]] = []
        self.closed: list[int] = []
        self.created: list[tuple[str, str]] = []

    async def list_open_issues_full(self, repo: str, *, limit: int = 20):  # noqa: ANN201
        return Ok(self._opens)

    async def get_pr_comments(self, repo: str, number: int) -> Result[list[str], Error]:
        return Ok(self._comments.get(number, []))

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]:
        self.posted.append((number, body))
        return Ok(None)

    async def set_issue_state(self, repo: str, number: int, state: str) -> Result[None, Error]:
        if state == "closed":
            self.closed.append(number)
        return Ok(None)

    async def create_issue(self, repo: str, title: str, body: str) -> Result[object, Error]:
        self.created.append((title, body))
        return Ok(None)


_EPIC_ROW = (73, "Épico: Torneio", _EPIC_BODY, ["epic"], "open")


async def test_tick_so_parecer_quando_todas_filhas_fecharam() -> None:
    # sem autoclose: posta parecer (com marker), NÃO fecha nem cria issue.
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    gw = _FakeGateway()
    out = await process_epic_closing_tick(gh, gw, repos=["acme/app"])
    assert out == [(73, "parecer")]
    assert len(gh.posted) == 1 and gh.posted[0][0] == 73
    assert CONCLUSION_MARKER in gh.posted[0][1]
    assert gh.closed == [] and gh.created == [] and gw.calls == 1


async def test_tick_autoclose_fecha_quando_completo() -> None:
    # autoclose + completo + 0 lacunas → FECHA o épico (sem marker, idempotência por estado).
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    out = await process_epic_closing_tick(gh, _FakeGateway(), repos=["acme/app"], autoclose=True)
    assert out == [(73, "fechado")]
    assert gh.closed == [73] and gh.created == []
    assert CONCLUSION_MARKER not in gh.posted[0][1]  # modo autoclose não usa marker


async def test_tick_autoclose_abre_followup_quando_lacuna() -> None:
    # autoclose + lacuna → abre issue de follow-up (filha do épico), NÃO fecha.
    comp = Completion(text="VEREDITO: incompleto\nRESUMO: faltou doc\nLACUNAS:\n- doc end-to-end",
                      model="judge")
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    out = await process_epic_closing_tick(
        gh, _FakeGateway(comp), repos=["acme/app"], autoclose=True
    )
    assert out == [(73, "follow-up")]
    assert gh.closed == [] and len(gh.created) == 1
    titulo, corpo = gh.created[0]
    assert "#73" in titulo and "doc end-to-end" in corpo and "Parte do épico #73" in corpo
    # o título NÃO pode conter "épico"/"epic": senão o is_epic dispara pelo título e o follow-up
    # vira "épico" → é destrinchado em micro-issues ao dirigir o pai (cascata #540 → #541-554).
    from roboto.agents.breakdown import is_epic
    assert not is_epic(titulo, corpo), f"follow-up não pode ser épico: {titulo!r}"


async def test_tick_pula_se_ha_filha_aberta() -> None:
    # #292 ainda ABERTA (aparece nos opens) → épico não terminou → não posta.
    opens = [_EPIC_ROW, (292, "Finalização", "Parte do épico #73.", [], "open")]
    gh = _FakeGithub(opens, {73: [_INDEX]})
    out = await process_epic_closing_tick(gh, _FakeGateway(), repos=["acme/app"])
    assert out == [] and gh.posted == []


async def test_tick_nao_recria_followup_aberto_fora_do_indice() -> None:
    # CAUSA do spam (#538/#539/#540): o follow-up que o tick cria declara "Parte do épico #N"
    # no CORPO, mas NÃO entra no índice. Se o guard só olhasse o índice (todo fechado), ele
    # revalidaria e criaria um follow-up NOVO a cada tick. Com o follow-up ABERTO contado como filha
    # (pelo marcador no corpo), o tick PULA — sem revalidar, sem criar outro.
    comp = Completion(text="VEREDITO: incompleto\nRESUMO: x\nLACUNAS:\n- y", model="judge")
    opens = [_EPIC_ROW, (538, "Follow-up do épico #73: lacunas", "Parte do épico #73.", [], "open")]
    gh = _FakeGithub(opens, {73: [_INDEX]})  # índice todo fechado; só o follow-up #538 aberto
    gw = _FakeGateway(comp)
    out = await process_epic_closing_tick(gh, gw, repos=["acme/app"], autoclose=True)
    assert out == [] and gh.created == [] and gw.calls == 0  # não revalida nem cria outro follow-up


async def test_followup_criado_carrega_o_marcador() -> None:
    # o comentário que acompanha a criação do follow-up tem o FOLLOWUP_MARKER (p/ o tick CONTAR).
    from roboto.app.epic_closing import FOLLOWUP_MARKER

    comp = Completion(text="VEREDITO: incompleto\nRESUMO: x\nLACUNAS:\n- y", model="judge")
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX]})
    out = await process_epic_closing_tick(
        gh, _FakeGateway(comp), repos=["acme/app"], autoclose=True
    )
    assert out == [(73, "follow-up")]
    assert FOLLOWUP_MARKER in gh.posted[0][1]  # o comentário marca → o próximo tick conta


async def test_circuit_breaker_escala_no_teto_de_followups() -> None:
    # CIRCUIT-BREAKER: já há 2 follow-ups (2 marcadores nos comentários) e max=2 → PARA de criar e
    # ESCALA pro humano (posta escalada idempotente), NÃO cria o 3º follow-up. Fim do loop (#77).
    from roboto.app.epic_closing import ESCALATION_MARKER, FOLLOWUP_MARKER

    comp = Completion(text="VEREDITO: incompleto\nRESUMO: x\nLACUNAS:\n- lacuna", model="judge")
    comments = [_INDEX, f"c1 {FOLLOWUP_MARKER}", f"c2 {FOLLOWUP_MARKER}"]  # 2 follow-ups já criados
    gh = _FakeGithub([_EPIC_ROW], {73: comments})
    out = await process_epic_closing_tick(
        gh, _FakeGateway(comp), repos=["acme/app"], autoclose=True, max_followups=2
    )
    assert out == [(73, "escala-humano")]
    assert gh.created == []  # NÃO criou o 3º follow-up
    assert ESCALATION_MARKER in gh.posted[0][1] and "decisão humana" in gh.posted[0][1].lower()


async def test_circuit_breaker_escala_idempotente() -> None:
    # já escalou antes (ESCALATION_MARKER presente) → não re-posta a escalada.
    from roboto.app.epic_closing import ESCALATION_MARKER, FOLLOWUP_MARKER

    comp = Completion(text="VEREDITO: incompleto\nRESUMO: x\nLACUNAS:\n- y", model="judge")
    comments = [_INDEX, FOLLOWUP_MARKER, FOLLOWUP_MARKER, f"{ESCALATION_MARKER} escalou"]
    gh = _FakeGithub([_EPIC_ROW], {73: comments})
    out = await process_epic_closing_tick(
        gh, _FakeGateway(comp), repos=["acme/app"], autoclose=True, max_followups=2
    )
    assert out == [(73, "escala-humano")]
    assert gh.posted == [] and gh.created == []  # nem re-posta a escalada nem cria follow-up


async def test_tick_idempotente_nao_reposta() -> None:
    # já tem comentário de conclusão (marker) → pula.
    gh = _FakeGithub([_EPIC_ROW], {73: [_INDEX, CONCLUSION_MARKER + "\nparecer anterior"]})
    gw = _FakeGateway()
    out = await process_epic_closing_tick(gh, gw, repos=["acme/app"])
    assert out == [] and gh.posted == [] and gw.calls == 0


async def test_tick_pula_epico_sem_indice() -> None:
    # épico sem comentário-índice (nunca destrinchado) → não conclui.
    gh = _FakeGithub([_EPIC_ROW], {73: ["bla bla"]})
    out = await process_epic_closing_tick(gh, _FakeGateway(), repos=["acme/app"])
    assert out == [] and gh.posted == []
