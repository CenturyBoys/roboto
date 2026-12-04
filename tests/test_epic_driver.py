"""Driver de épico (fatia 3 do épico #322)."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.epic_driver import (
    EpicChild,
    drive_epic,
    plan_epic,
    ready_issues,
)
from roboto.app.loops import process_driver_tick
from roboto.orchestrator.model import Error, GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok, Result

# DoR completo: passa em check_issue_readiness → o driver despacha IMPL (não refine).
_READY_BODY = (
    "Parte do épico #73\n"
    "## Contexto\nqualquer\n## Escopo\nqualquer\n"
    "## Critérios de aceite\n- [ ] faz X\n## DoD\n- testes verdes\n"
)

_T0 = datetime(2026, 11, 25, tzinfo=UTC)


def _issue(n: int, body: str, labels: list[str] | None = None) -> tuple:
    return (n, f"issue {n}", body, labels or [], "open")


class _FakeEpicGithub:
    def __init__(self, issues: list[tuple], bodies: dict[int, tuple[str, str]]) -> None:
        self._issues = issues
        self._bodies = bodies

    async def list_open_issues_full(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str, str, list[str], str]], Error]:
        return Ok(self._issues)

    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str], Error]:
        return Ok(self._bodies[number])


_EPIC_FIXTURE = {
    "issues": [
        (73, "Épico: Matchmaking", "", [], "open"),
        (287, "Implementar quórum", "Parte do épico #73", [], "open"),
    ],
    "bodies": {73: ("Épico: Matchmaking", ""), 287: ("Implementar quórum", "Parte do épico #73")},
}


async def test_driver_tick_despacha_refine_para_esqueleto_no_free() -> None:
    # épico #73 com 1 filha PRONTA mas esqueleto (DoR incompleto) → o tick despacha REFINE (≠ impl).
    github = _FakeEpicGithub(_EPIC_FIXTURE["issues"], _EPIC_FIXTURE["bodies"])  # type: ignore[arg-type]
    store = InMemoryStore()
    await process_driver_tick(
        store, github, tenant="acme", repos=["acme/app"], now=lambda: _T0, autonomy="free"
    )
    runs = [r for r in await store.list_runs("acme", 10) if r.issue_id == "287"]
    assert len(runs) == 1 and runs[0].agent == "refine"


async def test_driver_tick_careful_nao_avanca() -> None:
    # no careful o driver só anda no botão ▶ — o tick é no-op.
    github = _FakeEpicGithub(_EPIC_FIXTURE["issues"], _EPIC_FIXTURE["bodies"])  # type: ignore[arg-type]
    store = InMemoryStore()
    await process_driver_tick(
        store, github, tenant="acme", repos=["acme/app"], now=lambda: _T0, autonomy="careful"
    )
    assert await store.list_runs("acme", 10) == []


def test_ready_issues_respeita_dep_e_label() -> None:
    children = [
        EpicChild(10, deps=[], blocked=False),  # pronta (sem dep, sem label)
        EpicChild(11, deps=[10], blocked=False),  # #10 ainda aberta → espera
        EpicChild(12, deps=[], blocked=True),  # status:blocked → espera
    ]
    assert ready_issues(children, open_numbers={10, 11, 12}) == [10]
    # fechou a #10: ela sai das FILHAS abertas E das open_numbers → a #11 destrava
    children2 = [EpicChild(11, deps=[10], blocked=False), EpicChild(12, deps=[], blocked=True)]
    assert ready_issues(children2, open_numbers={11, 12}) == [11]


def test_plan_epic_acha_filhas_e_separa() -> None:
    opens = [
        _issue(10, "Parte do épico #7.\n\nFatia raiz."),  # filha pronta
        _issue(11, "Parte do épico #7.\n\nDepende de #10."),  # filha esperando a #10
        _issue(12, "Parte do épico #7.", ["status:blocked"]),  # filha bloqueada
        _issue(99, "issue solta, não é do épico"),  # não é filha
    ]
    plan = plan_epic(7, opens)
    assert plan.total == 3  # 3 filhas
    assert plan.ready == [10]
    assert set(plan.waiting) == {11, 12}


async def test_drive_epic_despacha_so_as_prontas() -> None:
    opens = [
        _issue(10, "Parte do épico #7."),
        _issue(11, "Parte do épico #7.\n\nDepende de #10."),
    ]
    disparados: list[int] = []

    async def list_full(repo: str) -> list:
        return opens

    async def is_active(n: int) -> bool:
        return False

    async def dispatch(n: int) -> bool:
        disparados.append(n)
        return True

    res = await drive_epic(
        repo="acme/app", epic=7, list_full=list_full, is_active=is_active, dispatch=dispatch,
    )
    assert res.dispatched == [10]  # só a pronta; a #11 espera a #10 fechar
    assert disparados == [10]


async def test_drive_epic_teto_de_budget_trava() -> None:
    # TETO DE BUDGET: se o gasto das filhas já passou do teto, NÃO despacha mais (freio autônomo).
    opens = [_issue(10, "Parte do épico #7.")]

    async def list_full(repo: str) -> list:
        return opens

    async def is_active(n: int) -> bool:
        return False

    async def dispatch(n: int) -> bool:
        raise AssertionError("não deveria despachar — budget estourado")

    async def spend_for(nums: list[int]) -> float:
        return 12.50  # já gastou US$12.50

    res = await drive_epic(
        repo="acme/app", epic=7, list_full=list_full, is_active=is_active, dispatch=dispatch,
        budget_usd=10.0, spend_for=spend_for,
    )
    assert res.budget_blocked is True
    assert res.dispatched == []
    assert res.spent_usd == 12.50 and res.budget_usd == 10.0


async def test_drive_epic_subdivide_filha_epico() -> None:
    # SUBDIVISÃO AUTOMÁTICA: filha que é ÉPICO não se implementa → subdivide (sub-issues esqueleto).
    opens = [
        (20, "Épico: fatia grande demais", "Parte do épico #7.", [], "open"),  # filha-épico
        _issue(21, "Parte do épico #7."),  # filha normal pronta
    ]
    subdivididas: list[int] = []

    async def list_full(repo: str) -> list:
        return opens

    async def is_active(n: int) -> bool:
        return False

    async def dispatch(n: int) -> bool:
        return True

    async def subdivide(n: int) -> list[int]:
        subdivididas.append(n)
        return [301, 302]  # criou 2 sub-issues

    res = await drive_epic(
        repo="acme/app", epic=7, list_full=list_full, is_active=is_active, dispatch=dispatch,
        subdivide=subdivide,
    )
    assert res.plan.to_subdivide == [20]  # a #20 (épico) vai pra subdivisão, não pra impl
    assert res.subdivided == [20] and subdivididas == [20]
    assert res.dispatched == [21]  # a #21 (normal) é despachada


async def test_drive_epic_nao_duplica_run_ativo() -> None:
    opens = [_issue(10, "Parte do épico #7.")]

    async def list_full(repo: str) -> list:
        return opens

    async def is_active(n: int) -> bool:
        return True  # já tem impl rodando

    async def dispatch(n: int) -> bool:
        raise AssertionError("não deveria despachar — já ativo")

    res = await drive_epic(
        repo="acme/app", epic=7, list_full=list_full, is_active=is_active, dispatch=dispatch,
    )
    assert res.dispatched == []
    assert res.plan.ready == [10]  # estava pronta, mas já rodando → não redispara


async def _seed_failed_impl(store: InMemoryStore, n: int) -> None:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="287", agent="impl",
        idempotency_key=f"impl:acme/app:287:fail{n}",
    )
    run, _ = await store.insert_run_if_absent(ev, _T0)
    await store.set_state(run.id, RunState.FAILED, _T0)


def _backoff_github() -> _FakeEpicGithub:
    issues = [
        (73, "Épico: Matchmaking", "", [], "open"),
        (287, "Implementar quórum", _READY_BODY, [], "open"),
    ]
    bodies = {73: ("Épico: Matchmaking", ""), 287: ("Implementar quórum", _READY_BODY)}
    return _FakeEpicGithub(issues, bodies)  # type: ignore[arg-type]


async def _impl_runs_287(store: InMemoryStore) -> list:
    return [
        r for r in await store.list_runs("acme", 50)
        if r.issue_id == "287" and r.agent == "impl"
    ]


async def test_driver_backoff_para_de_redispachar_apos_n_falhas(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # ANTI-BURN: #287 pronta p/ impl, mas já falhou 3x (teto) → o driver NÃO re-despacha (precisa
    # de humano). Era a causa do "15 runs da mesma issue queimando". Teto configurável.
    monkeypatch.setenv("ROBOTO_DRIVER_MAX_FAILS", "3")
    store = InMemoryStore()
    for i in range(3):
        await _seed_failed_impl(store, i)
    await process_driver_tick(
        store, _backoff_github(), tenant="acme", repos=["acme/app"],
        now=lambda: _T0, autonomy="free",
    )
    impl = await _impl_runs_287(store)
    assert len(impl) == 3  # nenhum run NOVO: continua só os 3 que falharam
    assert all(r.state is RunState.FAILED for r in impl)


async def test_driver_redispacha_abaixo_do_teto(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # controle: abaixo do teto (2 < 3 falhas) o driver AINDA re-despacha impl (não travou à toa).
    monkeypatch.setenv("ROBOTO_DRIVER_MAX_FAILS", "3")
    store = InMemoryStore()
    for i in range(2):
        await _seed_failed_impl(store, i)
    await process_driver_tick(
        store, _backoff_github(), tenant="acme", repos=["acme/app"],
        now=lambda: _T0, autonomy="free",
    )
    impl = await _impl_runs_287(store)
    assert len(impl) == 3  # os 2 que falharam + 1 NOVO despachado
    assert any(r.state is RunState.QUEUED for r in impl)
