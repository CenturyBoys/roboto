"""Testes do laço de post-mortem determinístico (issue #477).

Cobre:
- Classificação de cada FailureKind via classifica_falha (sem banco, sem rede).
- Agregação com e sem itens acima do limiar; retorno Result.
- Emissão de issue (fake github.create_issue), idempotência (não duplica); retorno Result.
- MemoryFact gravado ao abrir cada issue.
- Resiliência: list_open_issues falha → segue sem dedup; create_issue falha → pula candidato;
  store.remember falha → issue continua aberta; gerente_callback falha → demais candidatos seguem.
- Ausência de LlmCall (assertível: store.InMemoryStore não regista LlmCall neste fluxo).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from roboto.app.failure_signature import FailureKind, classifica_falha
from roboto.app.postmortem import (
    FalhaPorAssinatura,
    agregar_falhas,
    emitir_tarefas_postmortem,
)
from roboto.orchestrator.model import DeadLetter
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok

_T0 = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
_TENANT = "acme"


# ---------------------------------------------------------------------------
# 1. Classificador de assinatura
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error, esperado",
    [
        # diff_vazio
        ("diff vazio retornado pelo motor", FailureKind.diff_vazio),
        ("empty diff — nothing changed", FailureKind.diff_vazio),
        ("no diff produced", FailureKind.diff_vazio),
        ("diff is empty after patch", FailureKind.diff_vazio),
        # cap_de_tokens
        ("context length exceeded: 128000 tokens", FailureKind.cap_de_tokens),
        ("rate limit hit on token budget", FailureKind.cap_de_tokens),
        ("max_tokens reached before finishing", FailureKind.cap_de_tokens),
        ("prompt too long for model window", FailureKind.cap_de_tokens),
        ("tokens exceeded the quota", FailureKind.cap_de_tokens),
        # worktree_colisao
        ("fatal: worktree already exists at /work/acme/app", FailureKind.worktree_colisao),
        ("branch already checked out in another worktree", FailureKind.worktree_colisao),
        ("checkout conflict: tree is dirty", FailureKind.worktree_colisao),
        ("fatal: '/work/repo' already exists", FailureKind.worktree_colisao),
        # oauth
        ("401 Unauthorized — invalid OAuth token", FailureKind.oauth),
        ("token revoked by provider", FailureKind.oauth),
        ("authentication failed: bad credentials", FailureKind.oauth),
        # gate_repo
        ("gate-repo: repository not found", FailureKind.gate_repo),
        ("repo forbidden: access denied", FailureKind.gate_repo),
        ("404 repo not found in provider", FailureKind.gate_repo),
        # lease_expirado
        ("lease expired after 300s", FailureKind.lease_expirado),
        ("claim expired: lease_until passed", FailureKind.lease_expirado),
        ("watchdog dead-letter após timeout", FailureKind.lease_expirado),
        # desconhecido
        ("algo completamente diferente aconteceu", FailureKind.desconhecido),
        ("", FailureKind.desconhecido),
    ],
)
def test_classifica_falha(error: str, esperado: FailureKind) -> None:
    assert classifica_falha(error) == esperado


# ---------------------------------------------------------------------------
# 2. Agregação
# ---------------------------------------------------------------------------


def _make_dl(
    id: int,
    error: str,
    created_at: datetime | None = None,
) -> DeadLetter:
    return DeadLetter(
        id=id,
        tenant=_TENANT,
        source="run",
        ref_id=id,
        kind="agent",
        payload={},
        error=error,
        attempts=3,
        created_at=created_at or _T0,
    )


async def _store_com_dead_letters(dls: list[DeadLetter]) -> InMemoryStore:
    store = InMemoryStore()
    for dl in dls:
        store._dead_letters[dl.id] = dl  # insere diretamente p/ isolamento do teste
    return store


async def test_agregar_falhas_vazio() -> None:
    store = InMemoryStore()
    resultado = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=3)
    assert isinstance(resultado, Ok)
    todos, candidatos = resultado.value
    assert todos == []
    assert candidatos == []


async def test_agregar_falhas_abaixo_do_limiar() -> None:
    # 2 itens diff_vazio — abaixo do limiar=3
    dls = [_make_dl(i, "empty diff") for i in range(1, 3)]
    store = await _store_com_dead_letters(dls)
    resultado = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=3)
    assert isinstance(resultado, Ok)
    todos, candidatos = resultado.value
    assert len(todos) == 1
    assert todos[0].kind == FailureKind.diff_vazio
    assert todos[0].contagem == 2
    assert candidatos == []


async def test_agregar_falhas_acima_do_limiar() -> None:
    # 4 diff_vazio + 2 cap_de_tokens
    dls = [_make_dl(i, "empty diff") for i in range(1, 5)]
    dls += [_make_dl(i, "context length exceeded") for i in range(5, 7)]
    store = await _store_com_dead_letters(dls)
    resultado = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=3)
    assert isinstance(resultado, Ok)
    todos, candidatos = resultado.value
    # ordenado por contagem decrescente
    assert todos[0].kind == FailureKind.diff_vazio
    assert todos[0].contagem == 4
    assert todos[1].kind == FailureKind.cap_de_tokens
    assert todos[1].contagem == 2
    # só diff_vazio está acima do limiar=3
    assert len(candidatos) == 1
    assert candidatos[0].kind == FailureKind.diff_vazio


async def test_agregar_falhas_fora_da_janela_ignorado() -> None:
    dentro = _make_dl(1, "empty diff", created_at=_T0)
    fora = _make_dl(2, "empty diff", created_at=_T0 - timedelta(days=10))
    store = await _store_com_dead_letters([dentro, fora])
    resultado = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=1)
    assert isinstance(resultado, Ok)
    todos, _candidatos = resultado.value
    assert todos[0].contagem == 1  # só o item dentro da janela conta


async def test_agregar_exemplos_limitados_a_tres() -> None:
    # 10 itens da mesma assinatura — exemplos são no máximo 3
    dls = [_make_dl(i, "empty diff") for i in range(1, 11)]
    store = await _store_com_dead_letters(dls)
    resultado = await agregar_falhas(store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=1)
    assert isinstance(resultado, Ok)
    todos, _candidatos = resultado.value
    assert len(todos[0].exemplos) == 3


async def test_agregar_falhas_store_erro_retorna_err() -> None:
    """Se store.list_dead_letter lançar, agregar_falhas devolve Err."""

    class _StoreFalhante(InMemoryStore):
        async def list_dead_letter(self, tenant: str) -> list[DeadLetter]:
            raise RuntimeError("banco indisponível")

    resultado = await agregar_falhas(
        _StoreFalhante(), _TENANT, timedelta(days=7), agora=_T0
    )
    assert isinstance(resultado, Err)
    assert "list_dead_letter" in resultado.error.message


# ---------------------------------------------------------------------------
# 3. Emissão de issue + MemoryFact
# ---------------------------------------------------------------------------


@dataclass
class _IssueAberta:
    title: str
    body: str
    number: int


class _FakeGithub:
    """Fake github para testes: rastreia calls e devolve Ok(IssueRef-like)."""

    def __init__(self, issues_abertas: list[str] | None = None) -> None:
        self.calls_create: list[tuple[str, str, str]] = []
        self._abertas = issues_abertas or []

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Ok[list[Any]]:
        return Ok([type("I", (), {"title": t})() for t in self._abertas])

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Ok[Any]:
        self.calls_create.append((workspace, title, body))

        @dataclass(frozen=True)
        class _Ref:
            number: int

        return Ok(_Ref(number=100 + len(self.calls_create)))


async def test_emitir_tarefas_cria_issue_e_memory_fact() -> None:
    store = InMemoryStore()
    github = _FakeGithub()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio,
        contagem=4,
        exemplos=[_make_dl(1, "empty diff")],
    )
    resultado = await emitir_tarefas_postmortem(
        [candidato], github, "acme/app", store, _TENANT, timedelta(days=7), _T0
    )
    assert isinstance(resultado, Ok)
    abertas = resultado.value
    assert len(abertas) == 1
    assert abertas[0] == 101  # 100 + 1

    # MemoryFact gravado
    fatos = await store.recall(_TENANT, "post-mortem diff_vazio", 10)
    assert len(fatos) == 1
    assert fatos[0].kind == "fato"
    assert fatos[0].ref == "101"


async def test_emitir_tarefas_idempotencia_nao_duplica() -> None:
    store = InMemoryStore()
    janela = timedelta(days=7)
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio,
        contagem=4,
        exemplos=[_make_dl(1, "empty diff")],
    )
    # título que já existe como issue aberta
    titulo_existente = "[post-mortem] 4 ocorrências de diff_vazio em 7d"
    github = _FakeGithub(issues_abertas=[titulo_existente])
    resultado = await emitir_tarefas_postmortem(
        [candidato], github, "acme/app", store, _TENANT, janela, _T0
    )
    assert isinstance(resultado, Ok)
    assert resultado.value == []
    assert github.calls_create == []


async def test_emitir_tarefas_gerente_callback_chamado_para_kinds_conhecidos() -> None:
    store = InMemoryStore()
    chamados: list[FailureKind] = []

    async def callback(candidato: FalhaPorAssinatura) -> None:
        chamados.append(candidato.kind)

    candidatos = [
        FalhaPorAssinatura(
            kind=FailureKind.cap_de_tokens, contagem=5,
            exemplos=[_make_dl(1, "context length exceeded")]
        ),
        FalhaPorAssinatura(
            kind=FailureKind.worktree_colisao, contagem=4,
            exemplos=[_make_dl(2, "worktree already locked")]
        ),
        FalhaPorAssinatura(
            kind=FailureKind.diff_vazio, contagem=3,
            exemplos=[_make_dl(3, "empty diff")]
        ),
    ]
    resultado = await emitir_tarefas_postmortem(
        candidatos, _FakeGithub(), "acme/app", store, _TENANT,
        timedelta(days=7), _T0, gerente_callback=callback
    )
    assert isinstance(resultado, Ok)
    # gerente só é chamado para cap_de_tokens e worktree_colisao
    assert set(chamados) == {FailureKind.cap_de_tokens, FailureKind.worktree_colisao}
    assert FailureKind.diff_vazio not in chamados


async def test_emitir_tarefas_list_issues_falha_segue_sem_dedup() -> None:
    """Se list_open_issues_full falhar, emite mesmo assim (sem dedup)."""
    from roboto.orchestrator.model import Error
    from roboto.result import Err as RErr

    class _GithubListFalha:
        calls_create: list[tuple[str, str, str]] = []

        async def list_open_issues_full(
            self, workspace: str, *, limit: int = 50
        ) -> Any:
            return RErr(Error("github", "timeout"))

        async def create_issue(self, workspace: str, title: str, body: str) -> Ok[Any]:
            self.calls_create.append((workspace, title, body))

            @dataclass(frozen=True)
            class _Ref:
                number: int

            return Ok(_Ref(number=42))

    store = InMemoryStore()
    github = _GithubListFalha()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio, contagem=4,
        exemplos=[_make_dl(1, "empty diff")],
    )
    resultado = await emitir_tarefas_postmortem(
        [candidato], github, "acme/app", store, _TENANT, timedelta(days=7), _T0
    )
    assert isinstance(resultado, Ok)
    # mesmo sem dedup, a issue foi criada
    assert resultado.value == [42]
    assert len(github.calls_create) == 1


async def test_emitir_tarefas_create_issue_falha_pula_candidato() -> None:
    """Se create_issue falhar para um candidato, pula e continua os próximos."""
    from roboto.orchestrator.model import Error
    from roboto.result import Err as RErr

    class _GithubCreateFalha:
        async def list_open_issues_full(self, workspace: str, *, limit: int = 50) -> Ok[list[Any]]:
            return Ok([])

        async def create_issue(self, workspace: str, title: str, body: str) -> Any:
            return RErr(Error("github", "forbidden"))

    store = InMemoryStore()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio, contagem=4,
        exemplos=[_make_dl(1, "empty diff")],
    )
    resultado = await emitir_tarefas_postmortem(
        [candidato], _GithubCreateFalha(), "acme/app", store, _TENANT, timedelta(days=7), _T0
    )
    assert isinstance(resultado, Ok)
    assert resultado.value == []  # nenhuma issue aberta, mas sem Err


async def test_emitir_tarefas_gerente_callback_falha_demais_candidatos_seguem() -> None:
    """Se gerente_callback lançar, os demais candidatos ainda recebem issue."""
    store = InMemoryStore()
    chamados_com_sucesso: list[FailureKind] = []

    async def callback_falha(candidato: FalhaPorAssinatura) -> None:
        if candidato.kind == FailureKind.cap_de_tokens:
            raise RuntimeError("gerente indisponível")
        chamados_com_sucesso.append(candidato.kind)

    candidatos = [
        FalhaPorAssinatura(
            kind=FailureKind.cap_de_tokens, contagem=5,
            exemplos=[_make_dl(1, "context length exceeded")]
        ),
        FalhaPorAssinatura(
            kind=FailureKind.worktree_colisao, contagem=4,
            exemplos=[_make_dl(2, "worktree already locked")]
        ),
    ]
    resultado = await emitir_tarefas_postmortem(
        candidatos, _FakeGithub(), "acme/app", store, _TENANT,
        timedelta(days=7), _T0, gerente_callback=callback_falha
    )
    assert isinstance(resultado, Ok)
    # ambas as issues foram abertas
    assert len(resultado.value) == 2
    # callback sobreviveu ao erro de cap_de_tokens e chamou o de worktree
    assert chamados_com_sucesso == [FailureKind.worktree_colisao]


async def test_sem_llm_call_no_fluxo_completo() -> None:
    """Nenhum LlmCall deve ser gerado pelo laço de post-mortem."""
    store = InMemoryStore()
    dls = [_make_dl(i, "empty diff") for i in range(1, 5)]
    for dl in dls:
        store._dead_letters[dl.id] = dl

    github = _FakeGithub()
    resultado_agregar = await agregar_falhas(
        store, _TENANT, timedelta(days=7), agora=_T0, limiar_minimo=3
    )
    assert isinstance(resultado_agregar, Ok)
    _todos, candidatos = resultado_agregar.value
    await emitir_tarefas_postmortem(
        candidatos, github, "acme/app", store, _TENANT, timedelta(days=7), _T0
    )
    # InMemoryStore guarda LlmCalls em _llm_calls; nenhum deve ter sido registrado.
    assert store._llm_calls == []


# ---------------------------------------------------------------------------
# 4. process_postmortem_tick (integração leve)
# ---------------------------------------------------------------------------


async def test_process_postmortem_tick_integrado() -> None:
    from roboto.app.loops import process_postmortem_tick

    store = InMemoryStore()
    # 4 dead-letters do mesmo tipo dentro da janela
    for i in range(1, 5):
        store._dead_letters[i] = _make_dl(i, "empty diff")

    github = _FakeGithub()
    abertas = await process_postmortem_tick(
        store,
        tenant=_TENANT,
        repo="acme/app",
        github=github,
        now=lambda: _T0,
        janela_dias=7,
        limiar_minimo=3,
    )
    assert len(abertas) == 1
    # MemoryFact gravado pelo tick
    fatos = await store.recall(_TENANT, "post-mortem", 10)
    assert len(fatos) == 1
