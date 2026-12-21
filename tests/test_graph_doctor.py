"""Médico do grafo: destrava blocked, re-ancora órfão de épico fechado, limpa failed stale."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.graph_doctor import (
    ORPHAN_LABEL,
    is_orphan,
    is_spurious_failed,
    is_stale_block,
    pick_live_epic,
    process_graph_doctor_tick,
    wire_epic,
)
from roboto.issues.port import Issue, IssueId
from roboto.orchestrator.model import Error, Run, RunState
from roboto.result import Ok, Result


def _now() -> datetime:
    return datetime(2026, 11, 29, tzinfo=UTC)


def test_is_stale_block() -> None:
    assert is_stale_block([287], {287: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "closed"}) is True
    assert is_stale_block([287, 290], {287: "closed", 290: "open"}) is False  # uma aberta
    assert is_stale_block([], {}) is False  # sem dep → não mexe


class _FakeProvider:
    """Fake da porta: issues = {num: (body, state, labels)} ou {num: (body, state, labels, title)};
    grava remoções/adições/edições/comentários."""

    def __init__(self, issues: dict[int, tuple]) -> None:
        self._issues = issues
        self.removed: list[tuple[int, str]] = []
        self.added: list[tuple[int, str]] = []
        self.updated: dict[int, str] = {}  # num -> novo corpo
        self.comments: list[int] = []

    def _title(self, n: int) -> str:
        row = self._issues[n]
        return row[3] if len(row) > 3 else f"t{n}"

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        return Ok([
            Issue(id=IssueId.github(workspace, n), title=self._title(n), body=row[0],
                  state=row[1], labels=row[2])
            for n, row in self._issues.items() if row[1] == "open"
        ])

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        row = self._issues.get(id.number)
        return Ok(row[1] if row else "closed")

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        self.removed.append((id.number, label))
        return Ok(None)

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        self.added.append((id.number, label))
        return Ok(None)

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        self.updated[id.number] = body
        return Ok(None)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        self.comments.append(id.number)
        return Ok(None)


class _FakeStore:
    """Store mínimo: só ``list_runs`` (o que o healer de failed consulta)."""

    def __init__(self, failed: list[tuple[str, str]]) -> None:  # [(repo, issue_id)]
        self._failed = failed

    async def list_runs(self, tenant: str, limit: int, **_: object) -> list[Run]:
        return [
            Run(id=i, tenant=tenant, repo=repo, issue_id=iid, agent="impl",
                state=RunState.FAILED, attempt=0, idempotency_key=f"k{i}",
                created_at=_now(), updated_at=_now())
            for i, (repo, iid) in enumerate(self._failed)
        ]


async def test_destrava_quando_dep_fechou() -> None:
    gh = _FakeProvider({
        287: ("raiz", "closed", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep fechada → destrava
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert curados == [288]
    assert (288, "status:blocked") in gh.removed
    assert 288 in gh.comments


async def test_nao_mexe_com_dep_aberta() -> None:
    gh = _FakeProvider({
        287: ("raiz", "open", []),
        288: ("Depende de #287", "open", ["status:blocked"]),  # dep ainda aberta
    })
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_nao_mexe_bloqueio_sem_dep_rastreavel() -> None:
    # status:blocked SEM "Depende de #N" no corpo → motivo humano/outro; não toca
    gh = _FakeProvider({288: ("bloqueado por motivo manual", "open", ["status:blocked"])})
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.removed == []


async def test_ignora_issue_sem_label_de_bloqueio() -> None:
    gh = _FakeProvider({289: ("Depende de #288", "open", [])})  # sem status:blocked
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []


# --- órfão de épico fechado -------------------------------------------------------------------


def test_is_orphan() -> None:
    assert is_orphan([470], {470: "closed"}) is True
    assert is_orphan([470, 76], {470: "closed", 76: "closed"}) is True
    assert is_orphan([470, 632], {470: "closed", 632: "open"}) is False  # um pai vivo
    assert is_orphan([], {}) is False  # sem pai declarado


def test_pick_live_epic_por_referencia_e_irma() -> None:
    epics = [(632, "frentes: #508–#513 órfãs"), (700, "outro assunto")]
    assert pick_live_epic([508], epics) == 632  # referencia direta
    assert pick_live_epic([509, 508], [(632, "trata #508")]) == 632  # via irmã (#508) nos targets
    assert pick_live_epic([999], epics) is None  # ninguém referencia
    # #51 não casa #513 (token, não prefixo)
    assert pick_live_epic([513], [(632, "fala de #51 só")]) is None


def test_wire_epic_idempotente() -> None:
    assert "Parte do épico #632" in wire_epic("corpo", 632)
    ja = "corpo\n\nParte do épico #632."
    assert wire_epic(ja, 632) == ja  # não duplica


async def test_reancora_orfao_no_epico_vivo() -> None:
    gh = _FakeProvider({
        470: ("épico de resgate", "closed", ["epic"]),  # pai morto
        632: ("Frentes abertas: #508–#513 órfãs", "open", ["epic"]),  # épico vivo que referencia
        508: ("Parte do épico #470\n\nContrato", "open", ["arquitetura"]),  # órfã
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert 508 in curados
    assert "Parte do épico #632" in gh.updated[508]  # re-ancorada no vivo
    assert 508 in gh.comments


async def test_irmas_seguem_pelo_pai_morto_compartilhado() -> None:
    # #632 só cita #508 e #513 literalmente; #509–512 (mesmo pai morto #470) seguem via irmã.
    gh = _FakeProvider({
        470: ("épico de resgate", "closed", ["epic"]),
        632: ("Frentes: #508–#513 órfãs porque #470 fechou", "open", ["epic"]),
        508: ("Parte do épico #470", "open", ["arquitetura"]),
        509: ("Parte do épico #470", "open", []),
        510: ("Parte do épico #470", "open", []),
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert set(curados) == {508, 509, 510}
    for n in (508, 509, 510):
        assert "Parte do épico #632" in gh.updated[n]


async def test_orfao_sem_epico_vivo_vira_needs_human() -> None:
    gh = _FakeProvider({
        470: ("épico", "closed", ["epic"]),
        508: ("Parte do épico #470", "open", ["arquitetura"]),  # nenhum épico vivo a referencia
    })
    curados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert 508 in curados
    assert (508, ORPHAN_LABEL) in gh.added
    assert gh.updated == {}  # não re-ancorou às cegas


async def test_nao_mexe_filha_de_epico_vivo() -> None:
    gh = _FakeProvider({
        632: ("épico", "open", ["epic"]),
        508: ("Parte do épico #632", "open", ["arquitetura"]),  # pai vivo → não é órfã
    })
    assert await process_graph_doctor_tick(gh, repos=["o/r"], now=_now) == []
    assert gh.updated == {}


# --- status:failed espúrio --------------------------------------------------------------------


def test_is_spurious_failed() -> None:
    assert is_spurious_failed(["status:failed"], has_failed_run=False) is True
    assert is_spurious_failed(["status:failed"], has_failed_run=True) is False  # falha real
    assert is_spurious_failed(["arquitetura"], has_failed_run=False) is False  # sem o label


async def test_limpa_failed_espurio_sem_run() -> None:
    gh = _FakeProvider({508: ("contrato", "open", ["arquitetura", "status:failed"])})
    store = _FakeStore(failed=[])  # nenhum run FAILED p/ o 508
    curados = await process_graph_doctor_tick(
        gh, repos=["o/r"], now=_now, store=store, tenant="t"
    )
    assert 508 in curados
    assert (508, "status:failed") in gh.removed


async def test_preserva_failed_com_run_real() -> None:
    gh = _FakeProvider({680: ("impl", "open", ["status:failed"])})
    store = _FakeStore(failed=[("o/r", "680")])  # houve run FAILED de verdade
    curados = await process_graph_doctor_tick(
        gh, repos=["o/r"], now=_now, store=store, tenant="t"
    )
    assert 680 not in curados
    assert gh.removed == []


# --- #478: ciclo de dependências → localizar + escalar (não remove aresta) ---


def test_find_cycle_localiza() -> None:
    from roboto.app.issue_graph import find_cycle
    assert find_cycle({1: [2], 2: [3], 3: [1]})[:3]  # A→B→C→A
    assert find_cycle({1: [2], 2: [3]}) == []  # DAG sem ciclo
    assert find_cycle({}) == []


async def test_heal_cycles_escala_needs_human() -> None:
    from roboto.app.graph_doctor import CYCLE_LABEL
    # #508 Depende de #509 ; #509 Depende de #508 → ciclo
    gh = _FakeProvider({
        508: ("Depende de #509", "open", ["arquitetura"]),
        509: ("Depende de #508", "open", []),
    })
    tocados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert 508 in tocados and 509 in tocados
    assert (508, CYCLE_LABEL) in gh.added and (509, CYCLE_LABEL) in gh.added
    assert 508 in gh.comments and 509 in gh.comments


async def test_heal_cycles_dedup_pelo_label() -> None:
    from roboto.app.graph_doctor import CYCLE_LABEL
    # issue já marcada needs-human:cycle não é re-escalada (dedup por episódio)
    gh = _FakeProvider({
        508: ("Depende de #509", "open", [CYCLE_LABEL]),
        509: ("Depende de #508", "open", [CYCLE_LABEL]),
    })
    tocados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert tocados == [] and gh.added == []


async def test_grafo_saudavel_sem_ciclo_nao_escala() -> None:
    gh = _FakeProvider({
        508: ("raiz, não depende de ninguém", "open", []),
        509: ("Depende de #508", "open", []),
    })
    tocados = await process_graph_doctor_tick(gh, repos=["o/r"], now=_now)
    assert tocados == []
