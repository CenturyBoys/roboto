"""Laço de post-mortem (#477): agregação por assinatura + emissão idempotente de tarefa de harness.

Determinístico — sem LLM. Seed de dead-letters via runs reais (`dead_letter_run`), fake de provider.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roboto.app.failure_signature import FailureKind
from roboto.app.postmortem import (
    agregar_falhas,
    candidatos_acima,
    emitir_tarefas_postmortem,
    titulo_postmortem,
)
from roboto.issues.port import Issue, IssueId, IssueRef
from roboto.orchestrator.model import GithubEvent, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok

_TENANT = "acme"
_T0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_seq = 0


async def _seed_dl(store: InMemoryStore, error: str, now: datetime, n: int = 1) -> None:
    """Semeia ``n`` dead-letters com ``error`` e ``created_at=now`` (via run real)."""
    global _seq
    for _ in range(n):
        _seq += 1
        ev = GithubEvent(
            tenant=_TENANT, repo="o/r", issue_id="1", agent="impl",
            idempotency_key=f"k{_seq}",
        )
        run, _created = await store.insert_run_if_absent(ev, now)
        await store.set_state(run.id, RunState.RUNNING, now)
        await store.dead_letter_run(run.id, error, now)


class _FakeGH:
    def __init__(self, titulos_abertos: tuple[str, ...] = ()) -> None:
        self.created: list[tuple[str, str]] = []
        self._open = list(titulos_abertos)
        self._seq = 1000

    async def list_open_issues_full(self, workspace: str, *, limit: int = 50):  # type: ignore[no-untyped-def]
        return Ok([
            Issue(id=IssueId.github(workspace, 900 + i), title=t, body="", labels=[], state="open")
            for i, t in enumerate(self._open)
        ])

    async def create_issue(self, repo: str, title: str, body: str):  # type: ignore[no-untyped-def]
        self._seq += 1
        self.created.append((title, body))
        return Ok(IssueRef(id=IssueId.github(repo, self._seq)))


async def test_agregar_ordena_por_frequencia_decrescente() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "worktree already exists", _T0, n=3)
    await _seed_dl(store, "401 oauth token revoked", _T0, n=1)
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    assert [g.kind for g in grupos] == [FailureKind.worktree_colisao, FailureKind.oauth]
    assert grupos[0].contagem == 3 and len(grupos[0].exemplos) == 3  # exemplos capados em 3


async def test_agregar_filtra_pela_janela() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "empty diff", _T0, n=2)  # dentro
    await _seed_dl(store, "empty diff", _T0 - timedelta(days=30), n=5)  # fora da janela de 7d
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    assert len(grupos) == 1 and grupos[0].contagem == 2  # só as 2 recentes


async def test_candidatos_respeita_limiar_e_exclui_desconhecido() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "worktree already exists", _T0, n=3)  # >= limiar
    await _seed_dl(store, "oauth revoked", _T0, n=1)  # abaixo do limiar
    await _seed_dl(store, "coisa aleatória sem padrão", _T0, n=5)  # desconhecido → nunca é tarefa
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    cands = candidatos_acima(grupos, limiar_minimo=3)
    assert [c.kind for c in cands] == [FailureKind.worktree_colisao]  # só worktree (3 >= 3)


async def test_emitir_cria_issue_e_grava_memoryfact() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "worktree already exists", _T0, n=4)
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    cands = candidatos_acima(grupos, 3)
    gh = _FakeGH()
    criadas = await emitir_tarefas_postmortem(
        cands, gh, store, tenant=_TENANT, repo="o/r", janela=timedelta(days=7), now=_T0,  # type: ignore[arg-type]
    )
    assert len(criadas) == 1 and len(gh.created) == 1
    assert gh.created[0][0].startswith("[post-mortem] 4 ocorrências de worktree_colisao")
    # MemoryFact gravado com ref = nº da issue
    facts = [f for f in store._facts if f.ref == str(criadas[0])]
    assert len(facts) == 1 and facts[0].kind == "fato"


async def test_emitir_idempotente_nao_reabre() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "worktree already exists", _T0, n=4)
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    cands = candidatos_acima(grupos, 3)
    titulo = titulo_postmortem(cands[0], timedelta(days=7))
    gh = _FakeGH(titulos_abertos=(titulo,))  # já existe uma issue aberta com esse título
    criadas = await emitir_tarefas_postmortem(
        cands, gh, store, tenant=_TENANT, repo="o/r", janela=timedelta(days=7), now=_T0,  # type: ignore[arg-type]
    )
    assert criadas == [] and gh.created == []  # não reabriu


async def test_emitir_chama_gerente_so_em_cap_e_worktree() -> None:
    store = InMemoryStore()
    await _seed_dl(store, "worktree already exists", _T0, n=3)  # gerente resolve
    await _seed_dl(store, "403 permission denied repo", _T0, n=3)  # gate_repo: gerente NÃO
    grupos = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0)
    cands = candidatos_acima(grupos, 3)
    chamados: list[FailureKind] = []

    async def _gerente(cand) -> None:  # type: ignore[no-untyped-def]
        chamados.append(cand.kind)

    gh = _FakeGH()
    await emitir_tarefas_postmortem(
        cands, gh, store, tenant=_TENANT, repo="o/r", janela=timedelta(days=7), now=_T0,  # type: ignore[arg-type]
        gerente_callback=_gerente,
    )
    assert chamados == [FailureKind.worktree_colisao]  # gate_repo não aciona o gerente
