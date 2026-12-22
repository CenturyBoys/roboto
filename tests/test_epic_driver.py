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
from roboto.issues.port import Issue, IssueId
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
    def __init__(
        self,
        issues: list[tuple],
        bodies: dict[int, tuple[str, str]],
        comments: dict[int, list[str]] | None = None,
    ) -> None:
        self._issues = issues
        self._bodies = bodies
        self._comments = comments or {}

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        return Ok([
            Issue(id=IssueId.github(workspace, n), title=t, body=b, labels=lb, state=st)
            for (n, t, b, lb, st) in self._issues
        ])

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        title, body = self._bodies[id.number]
        # labels vêm da linha de `issues` (p/ o gate opt-in por label, #484) — [] se não listada.
        labels = next((lb for (n, _t, _b, lb, _st) in self._issues if n == id.number), [])
        return Ok(Issue(id=id, title=title, body=body, labels=labels))

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        return Ok(self._comments.get(id.number, []))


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


async def _seed_done_impl(store: InMemoryStore) -> None:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="287", agent="impl",
        idempotency_key="impl:acme/app:287:done",
    )
    run, _ = await store.insert_run_if_absent(ev, _T0)
    await store.set_state(run.id, RunState.DONE, _T0)


async def test_driver_nao_redispacha_issue_com_impl_done() -> None:
    # #455: um impl que CONCLUIU (DONE: PR aberto/mergeado OU no-op "já feito/revalidado") marca a
    # issue como resolvida p/ o driver → NÃO re-despacha. Era o loop #86→#90→#95 na revalidação.
    store = InMemoryStore()
    await _seed_done_impl(store)
    await process_driver_tick(
        store, _backoff_github(), tenant="acme", repos=["acme/app"],
        now=lambda: _T0, autonomy="free",
    )
    impl = await _impl_runs_287(store)
    assert len(impl) == 1 and impl[0].state is RunState.DONE  # nada NOVO despachado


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


# DoR completo SEM o marcador "Parte do épico #N" (prova a adoção pelo índice, não pelo corpo).
_READY_SEM_MARCADOR = (
    "## Contexto\nqualquer\n## Escopo\nqualquer\n"
    "## Critérios de aceite\n- [ ] faz X\n## DoD\n- testes verdes\n"
)


def test_plan_epic_adota_filha_do_indice_sem_marcador() -> None:
    # filha que NÃO cita "Parte do épico #7" no corpo só é adotada via índice do breakdown.
    opens = [_issue(10, "corpo sem marcador de épico", ["status:to-do"])]
    assert plan_epic(7, opens).total == 0  # sem índice → não é filha
    plan = plan_epic(7, opens, index_children=frozenset({10}))  # com índice → adotada e pronta
    assert plan.total == 1 and plan.ready == [10]


def test_plan_epic_dep_status_done_nao_bloqueia() -> None:
    # #455: a dep #11 está `status:done` (feita por no-op) mas o GitHub não a FECHOU → segue aberta.
    # ANTES isso bloqueava o #10 pra sempre (travava o épico, caso #663←#659-662). Agora: dep done =
    # resolvida → #10 fica PRONTA; e a própria #11 (done) sai do plano (não é mais tarefa).
    opens = [
        _issue(10, "Parte do épico #7.\nDepende de #11", ["status:to-do"]),
        _issue(11, "Parte do épico #7.", ["status:done"]),  # feita, mas ainda aberta
    ]
    plan = plan_epic(7, opens)
    assert plan.ready == [10]          # dep done não bloqueia → #10 pronta
    assert 11 not in plan.ready and 11 not in plan.waiting  # a done saiu do plano
    assert plan.total == 1             # só o #10 conta como filha a fazer


def test_plan_epic_dep_aberta_nao_feita_ainda_bloqueia() -> None:
    # controle: dep aberta e NÃO feita (status:to-do) continua bloqueando (não afrouxamos demais).
    opens = [
        _issue(10, "Parte do épico #7.\nDepende de #11", ["status:to-do"]),
        _issue(11, "Parte do épico #7.", ["status:to-do"]),
    ]
    plan = plan_epic(7, opens)
    assert plan.waiting == [10] or 10 in plan.waiting  # #10 espera a #11 (aberta, não feita)
    assert 10 not in plan.ready


def test_plan_epic_folha_com_checkbox_nao_vira_filha_epico() -> None:
    # filha-épico é sinal ESTRUTURAL (título/label), não prosa+checkbox: folha citando o épico
    # prosa + muitos checkboxes NÃO vai p/ subdivisão (bug #526) — tem de ser implementada.
    corpo = "Este épico (#7) saiu.\n" + "\n".join(f"- [ ] passo {i}" for i in range(18))
    opens = [(10, "Testar fluxo completo", corpo, ["status:to-do"], "open")]
    plan = plan_epic(7, opens, index_children=frozenset({10}))
    assert plan.to_subdivide == []  # NÃO é filha-épico
    assert plan.ready == [10]       # é implementável


async def test_driver_adota_filha_orfa_pelo_indice_e_despacha_impl() -> None:
    # CAUSA-RAIZ (#526): a filha perdeu/nunca teve "Parte do épico #80" no corpo, só aparece no
    # ÍNDICE do breakdown postado no épico. O driver tem de adotá-la assim mesmo e despachar IMPL —
    # senão fica órfã (nunca implementada); o epic-closing a conta e trava o épico pra sempre.
    issues = [
        (80, "Épico: ciclo de vida", "", ["epic"], "open"),
        (526, "Testar fluxo", _READY_SEM_MARCADOR, ["status:to-do"], "open"),  # sem marcador
    ]
    bodies = {80: ("Épico: ciclo de vida", ""), 526: ("Testar fluxo completo", _READY_SEM_MARCADOR)}
    comments = {80: ["- [ ] #526 — Testar fluxo completo de atualização"]}  # índice do breakdown
    github = _FakeEpicGithub(issues, bodies, comments)  # type: ignore[arg-type]
    store = InMemoryStore()
    await process_driver_tick(
        store, github, tenant="acme", repos=["acme/app"], now=lambda: _T0, autonomy="free"
    )
    runs = [r for r in await store.list_runs("acme", 10) if r.issue_id == "526"]
    assert len(runs) == 1 and runs[0].agent == "impl"  # adotada pelo índice → implementada


# --- #484: gate opt-in por label (uma 2ª instância só toca issues da SUA label) ---

# DoR completo E ancorada no épico #90 (senão o driver não a reconhece como filha).
_GATE_READY_BODY = (
    "Parte do épico #90\n"
    "## Contexto\nqualquer\n## Escopo\nqualquer\n"
    "## Critérios de aceite\n- [ ] faz X\n## DoD\n- testes verdes\n"
)
_GATE_FIXTURE_BODIES = {90: ("Épico: trilha X", ""), 91: ("Filha pronta", _GATE_READY_BODY)}


def _gate_github(child_labels: list[str]) -> _FakeEpicGithub:
    issues = [
        (90, "Épico: trilha X", "", ["epic"], "open"),
        (91, "Filha pronta", _GATE_READY_BODY, child_labels, "open"),
    ]
    return _FakeEpicGithub(issues, _GATE_FIXTURE_BODIES)  # type: ignore[arg-type]


async def test_driver_gate_despacha_filha_com_a_label() -> None:
    # trigger_label setado + filha CARREGA a label → despacha normalmente (impl, DoR completo).
    store = InMemoryStore()
    await process_driver_tick(
        store, _gate_github(["dogfood"]), tenant="acme", repos=["acme/app"], now=lambda: _T0,
        autonomy="free", trigger_label="dogfood",
    )
    runs = [r for r in await store.list_runs("acme", 10) if r.issue_id == "91"]
    assert len(runs) == 1 and runs[0].agent == "impl"


async def test_driver_gate_ignora_filha_sem_a_label() -> None:
    # trigger_label setado + filha NÃO carrega a label → NÃO despacha (bug do dogfood #484).
    store = InMemoryStore()
    await process_driver_tick(
        store, _gate_github(["status:to-do"]), tenant="acme", repos=["acme/app"], now=lambda: _T0,
        autonomy="free", trigger_label="dogfood",
    )
    assert [r for r in await store.list_runs("acme", 10) if r.issue_id == "91"] == []


async def test_driver_gate_vazio_reage_a_tudo() -> None:
    # trigger_label vazio (default) = compat: despacha mesmo sem label nenhuma (arenavalendo).
    store = InMemoryStore()
    await process_driver_tick(
        store, _gate_github([]), tenant="acme", repos=["acme/app"], now=lambda: _T0,
        autonomy="free",
    )
    runs = [r for r in await store.list_runs("acme", 10) if r.issue_id == "91"]
    assert len(runs) == 1 and runs[0].agent == "impl"
