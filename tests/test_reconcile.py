"""Reconciliar VERIFYING contra o PR (merged→DONE, fechado→ABANDONED), cobrindo impl e correct."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.reconcile import reconcile_verifying
from roboto.issues.port import IssueId, PrId
from roboto.orchestrator.model import Error, GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok, Result

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


class _Github:
    # merged: set de PRs mergeados; closed: set de PRs fechados (sem merge); ci_red: PRs com CI
    # vermelha (p/ o deadlock do correct/conflict preso em verifying).
    def __init__(
        self, merged: set[int], closed: set[int], ci_red: set[int] | None = None
    ) -> None:
        self._merged = merged
        self._closed = closed
        self._ci_red = ci_red or set()
        self.closed_by_fleet: set[int] = set()  # issues que o fleet FECHOU no merge (#455)

    async def pr_merged(self, id: PrId) -> Result[bool, Error]:
        return Ok(id.number in self._merged)

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        return Ok("closed" if id.number in self._closed or id.number in self._merged else "open")

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        if state == "closed":
            self.closed_by_fleet.add(id.number)
        return Ok(None)

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        return Ok("verify: teste falhou" if id.number in self._ci_red else "")


async def _verifying(store: InMemoryStore, agent: str, issue_id: str, key: str) -> int:
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id=issue_id, agent=agent, idempotency_key=key
    )
    r, _ = await store.insert_run_if_absent(ev, _T0)
    await store.set_state(r.id, RunState.VERIFYING, _T0)
    return r.id


async def _reconcile(store: InMemoryStore, gh: _Github) -> int:
    # o fake atende os dois ports (PR + estado da issue); passa o mesmo objeto nos dois params.
    return await reconcile_verifying(store, gh, gh, tenant="acme", now=_T0)


async def test_correct_run_merged_closes_to_done() -> None:
    # o bug: run CORRECT (issue_id = nº do PR) não tinha execution_pr e travava. Agora fecha.
    store = InMemoryStore()
    rid = await _verifying(store, "correct", "238", "k1")
    n = await _reconcile(store, _Github({238}, set()))
    assert n == 1
    assert store._runs[rid].state is RunState.DONE  # type: ignore[attr-defined]


async def test_correct_preso_em_verifying_com_ci_vermelha_vira_failed() -> None:
    # DEADLOCK (#614): correct em VERIFYING, PR ABERTO mas CI VERMELHA → nunca sai (não merge, não
    # fecha) e segura o lock. Agora o reconcile o move pra FAILED (libera o lock p/ o retry/escala).
    store = InMemoryStore()
    rid = await _verifying(store, "correct", "614", "k2")
    gh = _Github(set(), set(), ci_red={614})
    n = await _reconcile(store, gh)
    assert n == 1
    assert store._runs[rid].state is RunState.FAILED  # type: ignore[attr-defined]


async def test_correct_verifying_ci_ainda_pendente_fica_em_verifying() -> None:
    # CI pendente (check_failures vazio, não vermelho) → NÃO falha o run (espera o CI terminar).
    store = InMemoryStore()
    rid = await _verifying(store, "correct", "700", "k3")
    n = await _reconcile(store, _Github(set(), set()))
    assert n == 0
    assert store._runs[rid].state is RunState.VERIFYING  # type: ignore[attr-defined]


async def test_impl_verifying_ci_vermelha_fica_no_gate_humano() -> None:
    # impl (não correct/conflict) em verifying com CI vermelha NÃO é falhado — segue no gate humano
    # (design atual); o reconcile só destrava os laços automáticos (correct/conflict). PR linkado
    # (execution_pr) p/ chegar na checagem de CI e provar que o impl é poupado LÁ.
    store = InMemoryStore()
    rid = await _verifying(store, "impl", "42", "k4")
    await store.set_execution_pr(rid, 701, "http://pr/701", "diff", _T0)
    gh = _Github(set(), set(), ci_red={701})
    n = await _reconcile(store, gh)
    assert n == 0
    assert store._runs[rid].state is RunState.VERIFYING  # type: ignore[attr-defined]


async def test_impl_run_merged_via_execution_pr() -> None:
    store = InMemoryStore()
    rid = await _verifying(store, "impl", "231", "k2")
    await store.set_execution_pr(rid, 238, "https://x/238", "diff", _T0)
    await _reconcile(store, _Github({238}, set()))
    assert store._runs[rid].state is RunState.DONE  # type: ignore[attr-defined]


async def test_merge_grava_decisao_no_second_brain() -> None:
    # Fatia 1: merge → DONE também registra a DECISÃO "implementada e mergeada" (greppável)
    store = InMemoryStore()
    await _verifying(store, "correct", "238", "k-mem")
    await _reconcile(store, _Github({238}, set()))
    facts = await store.recall("acme", "implementada mergeada", 5)
    # RF7: ref canônico por provedor (gh:repo#N), não mais o `#N` nu.
    assert any(f.kind == "decisão" and f.ref == "gh:acme/app#238" for f in facts)


async def test_closed_without_merge_abandons() -> None:
    store = InMemoryStore()
    rid = await _verifying(store, "correct", "999", "k3")
    await _reconcile(store, _Github(set(), {999}))
    assert store._runs[rid].state is RunState.ABANDONED  # type: ignore[attr-defined]


async def test_open_pr_stays_verifying() -> None:
    store = InMemoryStore()
    rid = await _verifying(store, "correct", "500", "k4")
    n = await _reconcile(store, _Github(set(), set()))
    assert n == 0
    assert store._runs[rid].state is RunState.VERIFYING  # type: ignore[attr-defined]


async def test_non_verifying_untouched() -> None:
    store = InMemoryStore()
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="238", agent="impl", idempotency_key="k5"
    )
    r, _ = await store.insert_run_if_absent(ev, _T0)  # fica QUEUED
    await _reconcile(store, _Github({238}, set()))
    assert store._runs[r.id].state is RunState.QUEUED  # type: ignore[attr-defined]


async def test_impl_merged_fleet_fecha_a_issue() -> None:
    # #455: PR mergeado → o fleet FECHA a issue (o "Closes #N" do GitHub não é confiável; a #629
    # ficou aberta mesmo com o Closes). Só pro run de IMPL (issue_id = issue real).
    store = InMemoryStore()
    rid = await _verifying(store, "impl", "629", "k9")
    await store.set_execution_pr(rid, 645, "https://x/645", "diff", _T0)
    gh = _Github({645}, set())
    await _reconcile(store, gh)
    assert store._runs[rid].state is RunState.DONE  # type: ignore[attr-defined]
    assert 629 in gh.closed_by_fleet  # a issue-mãe foi fechada pelo fleet no merge


async def test_correct_merged_nao_fecha_issue() -> None:
    # correct: issue_id = nº do PR (não issue) → NÃO fecha nada (senão fecharia um "PR como issue").
    store = InMemoryStore()
    await _verifying(store, "correct", "238", "kc")
    gh = _Github({238}, set())
    await _reconcile(store, gh)
    assert 238 not in gh.closed_by_fleet
