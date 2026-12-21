"""Gatilho por polling de PR com debounce (Trilha B, #166) — lógica pura + tick com fakes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roboto.app.pr_poll import decide_pr, process_pr_poll_tick
from roboto.orchestrator.model import PrState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_DB = timedelta(minutes=30)


def test_first_sight_records_no_dispatch() -> None:
    d = decide_pr(1, "sha1", None, _T0, _DB)
    assert d.dispatch is False
    assert d.new_state == PrState("sha1", _T0, "")


def test_commit_change_resets_debounce() -> None:
    prev = PrState("sha1", _T0, "")
    d = decide_pr(1, "sha2", prev, _T0 + timedelta(minutes=5), _DB)
    assert d.dispatch is False
    assert d.new_state.last_seen_sha == "sha2"
    assert d.new_state.last_activity_at == _T0 + timedelta(minutes=5)


def test_stable_past_debounce_dispatches() -> None:
    prev = PrState("sha1", _T0, "")
    d = decide_pr(1, "sha1", prev, _T0 + timedelta(minutes=31), _DB)
    assert d.dispatch is True
    assert d.new_state.reviewed_sha == "sha1"


def test_stable_within_debounce_waits() -> None:
    prev = PrState("sha1", _T0, "")
    d = decide_pr(1, "sha1", prev, _T0 + timedelta(minutes=10), _DB)
    assert d.dispatch is False


def test_poll_preserva_approved_e_merge_tries() -> None:
    # CAUSA-RAIZ dos limbos de verifying: o poll NÃO pode zerar o gate de merge que o review setou.
    # O review grava approved=True com last_seen_sha="" (sem o sha real) → o poll via "sha mudou" e
    # reconstruía o PrState do zero, apagando approved → auto-merge nunca mergeava → run preso.
    aprovado = PrState("", _T0, "", approved=True, merge_tries=2)
    # (a) sha "mudou" (de "" p/ o sha real): preserva approved/merge_tries
    d1 = decide_pr(1, "shaReal", aprovado, _T0 + timedelta(minutes=1), _DB)
    assert d1.new_state.approved is True and d1.new_state.merge_tries == 2
    assert d1.new_state.last_seen_sha == "shaReal"
    # (b) estável além do debounce (dispara review): também preserva
    prev2 = PrState("shaReal", _T0, "", approved=True, merge_tries=1)
    d2 = decide_pr(1, "shaReal", prev2, _T0 + timedelta(minutes=31), _DB)
    assert d2.dispatch is True and d2.new_state.approved is True and d2.new_state.merge_tries == 1


def test_already_reviewed_sha_is_noop() -> None:
    prev = PrState("sha1", _T0, "sha1")
    d = decide_pr(1, "sha1", prev, _T0 + timedelta(hours=2), _DB)
    assert d.dispatch is False


def test_ci_flip_apos_review_redispara() -> None:
    # resiliência: commit JÁ avaliado, mas a CI VIROU vermelha depois (scan lento) → re-dispara o
    # correct (ci_recheck) sem commit novo. Preserva o reviewed_sha (não "re-avalia" o review).
    prev = PrState("sha1", _T0, "sha1")
    d = decide_pr(1, "sha1", prev, _T0 + timedelta(hours=2), _DB, ci_failed=True)
    assert d.dispatch is True
    assert d.ci_recheck is True
    assert d.new_state == prev  # estado inalterado (dedup é pela chave do run)


class _FakeGH:
    def __init__(
        self, prs: list[tuple[int, str]], ci_failed: bool = False, mergeable_state: str = "clean"
    ) -> None:
        self._prs = prs
        self._ci_failed = ci_failed
        self._mergeable_state = mergeable_state

    async def list_open_prs(self, workspace: str):  # type: ignore[no-untyped-def]
        return Ok(self._prs)

    async def checks_failed(self, workspace: str, sha: str):  # type: ignore[no-untyped-def]
        return Ok(self._ci_failed)

    async def pr_mergeable_state(self, id):  # type: ignore[no-untyped-def]
        return Ok(self._mergeable_state)


async def test_tick_dispatches_correct_after_debounce() -> None:
    store = InMemoryStore()
    gh = _FakeGH([(7, "shaX", "alice")])
    # 1ª passada: só registra o PR, nada enfileirado (espera estabilizar)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0, debounce_seconds=1800
    )
    assert await store.list_runs("acme", 10) == []
    # 2ª passada 31 min depois, MESMO sha: estabilizou -> enfileira um `correct`
    later = _T0 + timedelta(minutes=31)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: later, debounce_seconds=1800
    )
    runs = await store.list_runs("acme", 10)
    assert len(runs) == 1
    assert runs[0].agent == "correct"
    assert runs[0].issue_id == "7"


async def test_cap_para_de_enfileirar_correct_apos_N_tentativas() -> None:
    # CIRCUIT-BREAKER (#614): já houve `max_correct` runs de `correct` neste PR e a CI segue
    # vermelha → o poll PARA de re-enfileirar (era spam que travava: 4 correct no mesmo PR).
    from roboto.orchestrator.model import GithubEvent

    store = InMemoryStore()
    # 3 correct já rodados pro PR #77 (issue_id = nº do PR nos runs de correct)
    for i in range(3):
        ev = GithubEvent(
            tenant="acme", repo="acme/app", issue_id="77", agent="correct", idempotency_key=f"c{i}"
        )
        await store.insert_run_if_absent(ev, _T0)
    gh = _FakeGH([(77, "shaNovo", "alice")], ci_failed=True)  # CI vermelha antecipa o disparo
    # 1ª passada registra o PR; 2ª (CI vermelha) tentaria disparar — mas o cap (3) BARRA o 4º
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0,
        debounce_seconds=1800, max_correct=3,
    )
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0 + timedelta(minutes=1),
        debounce_seconds=1800, max_correct=3,
    )
    # continua com 3 (NÃO enfileirou o 4º) — cap respeitado
    correct_runs = [r for r in await store.list_runs("acme", 20) if r.agent == "correct"]
    assert len(correct_runs) == 3


async def test_cap_ignora_correct_que_morreu_em_infra() -> None:
    # #455: os 3 correct anteriores morreram em INFRA (colisão de worktree) antes de corrigir — não
    # são tentativa real, não gastam o cap. O poll AINDA enfileira um correct (não barra mudo).
    from roboto.orchestrator.model import GithubEvent, RunState

    store = InMemoryStore()
    for i in range(3):
        ev = GithubEvent(
            tenant="acme", repo="acme/app", issue_id="77", agent="correct", idempotency_key=f"c{i}"
        )
        r, _ = await store.insert_run_if_absent(ev, _T0)
        await store.set_state(r.id, RunState.FAILED, _T0)
        await store.append_session_event(
            "acme", r.id, "message", _T0,
            text="⚠️ execução falhou: roboto/run-44 already used by worktree",
        )
    gh = _FakeGH([(77, "shaNovo", "alice")], ci_failed=True)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0,
        debounce_seconds=1800, max_correct=3,
    )
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0 + timedelta(minutes=1),
        debounce_seconds=1800, max_correct=3,
    )
    # enfileirou mais um correct (as 3 falhas de infra não contaram) — 4 no total
    correct_runs = [r for r in await store.list_runs("acme", 20) if r.agent == "correct"]
    assert len(correct_runs) == 4


async def test_pr_dirty_enfileira_conflict_resolve() -> None:
    # DEADLOCK do #582: PR 'dirty' (conflito) → o review bloqueia (não aprova) e o auto-merge só
    # resolve em APROVADO → encalha. Agora o poll enfileira um `conflict` no dirty (independente de
    # aprovação), com resolve_conflicts ligado. E NÃO dispara correct/review neste tick.
    store = InMemoryStore()
    gh = _FakeGH([(582, "shaDirty", "alice")], mergeable_state="dirty")
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0,
        debounce_seconds=1800, resolve_conflicts=True,
    )
    runs = await store.list_runs("acme", 10)
    assert len(runs) == 1 and runs[0].agent == "conflict" and runs[0].issue_id == "582"


async def test_pr_dirty_sem_resolve_conflicts_nao_enfileira() -> None:
    # auto-merge OFF (resolve_conflicts=False) → não enfileira conflict (deixa pro humano).
    store = InMemoryStore()
    gh = _FakeGH([(582, "shaDirty", "alice")], mergeable_state="dirty")
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0,
        debounce_seconds=1800, resolve_conflicts=False,
    )
    assert [r for r in await store.list_runs("acme", 10) if r.agent == "conflict"] == []


def test_is_bot_author() -> None:
    from roboto.app.pr_poll import is_bot_author

    assert is_bot_author("renovate[bot]")
    assert is_bot_author("dependabot[bot]")
    assert is_bot_author("github-actions[bot]")
    assert not is_bot_author("alice")
    assert not is_bot_author("XimitGaia")


async def test_tick_skips_bot_prs() -> None:
    # polling PULA PRs de bot (renovate/dependabot) — não gasta token revisando PR de dependência
    store = InMemoryStore()
    gh = _FakeGH([(9, "shaB", "renovate[bot]")])
    later = _T0 + timedelta(minutes=31)
    for t in (_T0, later):  # mesmo estabilizando, nunca enfileira
        await process_pr_poll_tick(
            gh, store, tenant="acme", repos=["acme/app"], now=lambda t=t: t, debounce_seconds=1800
        )
    assert await store.list_runs("acme", 10) == []  # nenhum run p/ PR de bot


async def test_tick_ci_failed_dispatches_before_debounce() -> None:
    # check_suite falhou -> antecipa o `correct` sem esperar o debounce de 30 min (#166).
    store = InMemoryStore()
    gh = _FakeGH([(7, "shaX", "alice")], ci_failed=True)
    # 1ª passada: registra o PR (ainda não avalia)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: _T0, debounce_seconds=1800
    )
    assert await store.list_runs("acme", 10) == []
    # 2ª passada 1 min depois (DENTRO do debounce), mas CI falhou -> dispara já
    later = _T0 + timedelta(minutes=1)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: later, debounce_seconds=1800
    )
    runs = await store.list_runs("acme", 10)
    assert len(runs) == 1 and runs[0].agent == "correct"


async def test_tick_ci_flip_apos_review_redispara_e_deduplica() -> None:
    # O BURACO do #318: PR JÁ avaliado (reviewed_sha == head) e a CI (scan lento) vira vermelha
    # DEPOIS → o poll re-dispara o correct SOZINHO, sem commit novo nem botão. E não repete.
    store = InMemoryStore()
    await store.set_pr_state("acme", "acme/app", 7, PrState("shaX", _T0, "shaX"))  # já avaliado
    gh = _FakeGH([(7, "shaX", "alice")], ci_failed=True)
    t1 = _T0 + timedelta(minutes=1)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: t1, debounce_seconds=1800
    )
    runs = await store.list_runs("acme", 10)
    assert len(runs) == 1 and runs[0].agent == "correct"  # re-disparou por CI vermelha pós-review
    # 2ª passada: CI ainda vermelha, MESMO sha → dedup pela chave (não cria run duplicado)
    t2 = t1 + timedelta(minutes=1)
    await process_pr_poll_tick(
        gh, store, tenant="acme", repos=["acme/app"], now=lambda: t2, debounce_seconds=1800
    )
    assert len(await store.list_runs("acme", 10)) == 1  # sem spam


async def test_tick_gated_nao_toca_pr() -> None:
    # #484: com trigger_label setado (instância dogfood) o poll NÃO despacha correct em PR algum —
    # era o bug que fez a 2ª instância rodar `correct` sobre um PR HUMANO do repo-alvo.
    store = InMemoryStore()
    gh = _FakeGH([(7, "shaX", "alice")])
    later = _T0 + timedelta(minutes=31)
    for t in (_T0, later):  # mesmo estabilizando além do debounce, gated = no-op
        await process_pr_poll_tick(
            gh, store, tenant="acme", repos=["acme/app"], now=lambda t=t: t,
            debounce_seconds=1800, trigger_label="dogfood",
        )
    assert await store.list_runs("acme", 10) == []
