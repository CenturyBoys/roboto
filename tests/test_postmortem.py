"""Post-mortem determinístico (issue #477) — testes sem banco nem rede.

Cobre:
- Classificação de cada FailureKind via classifica_falha.
- Agregação com e sem itens acima do limiar.
- Emissão de issue (fake github.create_issue) para candidatos acima do limiar.
- Idempotência: não duplica issue já aberta.
- MemoryFact gravado ao abrir cada issue.
- Ausência de LlmCall no laço (assertível via InMemoryStore).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from roboto.app.failure_signature import FailureKind, classifica_falha
from roboto.app.postmortem import FalhaPorAssinatura, agregar_falhas, emitir_tarefas_postmortem
from roboto.orchestrator.model import DeadLetter, Error
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok, Result

# ---------------------------------------------------------------------------
# helpers de fixture
# ---------------------------------------------------------------------------

_AGORA = datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)
_JANELA = timedelta(days=7)
_TENANT = "acme"


def _dl(
    id: int,
    error: str,
    created_at: datetime | None = None,
) -> DeadLetter:
    return DeadLetter(
        id=id,
        tenant=_TENANT,
        source="run",
        ref_id=id,
        kind="worker",
        payload={},
        error=error,
        attempts=3,
        created_at=created_at or _AGORA,
    )


# ---------------------------------------------------------------------------
# 1. Classificação de cada FailureKind
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error,esperado",
    [
        ("git: empty diff — nothing to commit", FailureKind.diff_vazio),
        ("diff is empty, no changes to commit here", FailureKind.diff_vazio),
        ("Context length exceeded: max_tokens reached", FailureKind.cap_de_tokens),
        ("rate limit exceeded for token quota", FailureKind.cap_de_tokens),
        ("fatal: branch 'roboto/run-7' already checked out", FailureKind.worktree_colisao),
        ("worktree collision on run-42", FailureKind.worktree_colisao),
        ("401 Unauthorized — bad credentials", FailureKind.oauth),
        ("OAuth2 token invalid: access_denied", FailureKind.oauth),
        ("mypy: check failed on 3 files", FailureKind.gate_repo),
        ("ruff reported lint errors", FailureKind.gate_repo),
        ("watchdog: run RUNNING zumbi há 600s", FailureKind.lease_expirado),
        ("lease_until atingido, run abandonado", FailureKind.lease_expirado),
        ("algo completamente inexplicável XYZ", FailureKind.desconhecido),
    ],
)
def test_classifica_falha_cobre_todos_os_kinds(error: str, esperado: FailureKind) -> None:
    assert classifica_falha(error) == esperado


def test_classifica_falha_e_puro() -> None:
    """Chamas repetidas com o mesmo input devolvem o mesmo kind (determinismo)."""
    err = "empty diff"
    assert classifica_falha(err) == classifica_falha(err)


# ---------------------------------------------------------------------------
# 2. Agregação
# ---------------------------------------------------------------------------


async def _store_com_dead_letters(itens: list[DeadLetter]) -> InMemoryStore:
    store = InMemoryStore()
    for dl in itens:
        # injeta diretamente no dict interno (não há API de insert; usamos o dict privado)
        store._dead_letters[dl.id] = dl  # type: ignore[attr-defined]
    return store


async def test_agregar_falhas_ordena_por_frequencia() -> None:
    store = await _store_com_dead_letters([
        _dl(1, "empty diff"),
        _dl(2, "empty diff"),
        _dl(3, "empty diff"),
        _dl(4, "empty diff"),  # 4 × diff_vazio
        _dl(5, "rate limit exceeded"),
        _dl(6, "rate limit exceeded"),
        _dl(7, "rate limit exceeded"),  # 3 × cap_de_tokens
    ])
    resultado = await agregar_falhas(store, _TENANT, _JANELA, agora=_AGORA, limiar_minimo=3)
    assert len(resultado) == 2
    assert resultado[0].kind == FailureKind.diff_vazio
    assert resultado[0].contagem == 4
    assert resultado[1].kind == FailureKind.cap_de_tokens
    assert resultado[1].contagem == 3


async def test_agregar_falhas_abaixo_do_limiar_nao_entra() -> None:
    store = await _store_com_dead_letters([
        _dl(1, "empty diff"),
        _dl(2, "empty diff"),  # 2 — abaixo de limiar=3
    ])
    resultado = await agregar_falhas(store, _TENANT, _JANELA, agora=_AGORA, limiar_minimo=3)
    assert resultado == []


async def test_agregar_falhas_fora_da_janela_ignorado() -> None:
    fora = _AGORA - timedelta(days=10)
    store = await _store_com_dead_letters([
        _dl(1, "empty diff", created_at=fora),
        _dl(2, "empty diff", created_at=fora),
        _dl(3, "empty diff", created_at=fora),
        _dl(4, "empty diff", created_at=fora),  # 4 itens mas fora da janela
    ])
    resultado = await agregar_falhas(store, _TENANT, _JANELA, agora=_AGORA, limiar_minimo=3)
    assert resultado == []


async def test_agregar_falhas_exemplos_limitados_a_tres() -> None:
    store = await _store_com_dead_letters([_dl(i, "empty diff") for i in range(1, 7)])  # 6 itens
    resultado = await agregar_falhas(store, _TENANT, _JANELA, agora=_AGORA, limiar_minimo=3)
    assert len(resultado[0].exemplos) == 3


# ---------------------------------------------------------------------------
# 3. Emissão de issues (fake GitHub)
# ---------------------------------------------------------------------------


class _FakeGithub:
    """Fake injetável: simula create_issue e list_open_issues sem rede."""

    def __init__(
        self,
        *,
        issues_abertas: list[tuple[int, str]] | None = None,
        proximo_numero: int = 101,
        falhar: bool = False,
    ) -> None:
        self._issues_abertas = list(issues_abertas or [])
        self._proximo_numero = proximo_numero
        self._falhar = falhar
        self.issues_criadas: list[tuple[str, str]] = []  # (título, corpo)

    async def create_issue(
        self, repo: str, title: str, body: str
    ) -> Result[Any, Error]:
        if self._falhar:
            return Err(Error("github", "simulação de erro"))
        from roboto.github.app import IssueRef

        self.issues_criadas.append((title, body))
        ref = IssueRef(repo=repo, number=self._proximo_numero, url=f"https://gh/{self._proximo_numero}")
        self._proximo_numero += 1
        return Ok(ref)

    async def list_open_issues(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        return Ok(list(self._issues_abertas))


async def test_emitir_cria_issue_por_candidato() -> None:
    store = InMemoryStore()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.cap_de_tokens,
        contagem=5,
        exemplos=[_dl(1, "rate limit exceeded")],
    )
    gh = _FakeGithub()
    resultado = await emitir_tarefas_postmortem(
        [candidato], gh, "acme/app", store, _TENANT, _JANELA, agora=_AGORA
    )
    assert isinstance(resultado, Ok)
    assert len(resultado.value) == 1
    assert len(gh.issues_criadas) == 1
    titulo, corpo = gh.issues_criadas[0]
    assert "[post-mortem]" in titulo
    assert "cap_de_tokens" in titulo
    assert "5" in titulo


async def test_emitir_registra_memory_fact() -> None:
    store = InMemoryStore()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio,
        contagem=4,
        exemplos=[_dl(1, "empty diff")],
    )
    gh = _FakeGithub(proximo_numero=200)
    await emitir_tarefas_postmortem(
        [candidato], gh, "acme/app", store, _TENANT, _JANELA, agora=_AGORA
    )
    # o MemoryFact deve referenciar o número da issue recém-criada
    fatos = await store.recall(_TENANT, "post-mortem diff_vazio", 10)
    assert any("200" in f.ref for f in fatos)


async def test_emitir_idempotencia_nao_duplica() -> None:
    """Não abre segunda issue se já existe aberta com o mesmo título."""
    store = InMemoryStore()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio,
        contagem=4,
        exemplos=[_dl(1, "empty diff")],
    )
    # prepara o título que seria criado
    from roboto.app.postmortem import _titulo_issue  # type: ignore[attr-defined]
    titulo_esperado = _titulo_issue(candidato, _JANELA)

    gh = _FakeGithub(issues_abertas=[(99, titulo_esperado)])
    resultado = await emitir_tarefas_postmortem(
        [candidato], gh, "acme/app", store, _TENANT, _JANELA, agora=_AGORA
    )
    assert isinstance(resultado, Ok)
    assert resultado.value == []  # nenhuma issue nova criada
    assert gh.issues_criadas == []


async def test_emitir_retorna_err_se_github_falha() -> None:
    store = InMemoryStore()
    candidato = FalhaPorAssinatura(
        kind=FailureKind.diff_vazio,
        contagem=4,
        exemplos=[_dl(1, "empty diff")],
    )
    gh = _FakeGithub(falhar=True)
    resultado = await emitir_tarefas_postmortem(
        [candidato], gh, "acme/app", store, _TENANT, _JANELA, agora=_AGORA
    )
    assert isinstance(resultado, Err)


# ---------------------------------------------------------------------------
# 4. Ausência de LlmCall no laço (nenhuma chamada de modelo)
# ---------------------------------------------------------------------------


async def test_postmortem_nao_gera_llm_call() -> None:
    store = await _store_com_dead_letters([_dl(i, "empty diff") for i in range(1, 5)])
    candidatos = await agregar_falhas(store, _TENANT, _JANELA, agora=_AGORA, limiar_minimo=3)

    gh = _FakeGithub()
    await emitir_tarefas_postmortem(
        candidatos, gh, "acme/app", store, _TENANT, _JANELA, agora=_AGORA
    )
    # o store de memória acumula todos os LlmCall registrados; nenhum deve existir
    chamadas = await store.llm_calls(_TENANT, 100)
    assert chamadas == []


# ---------------------------------------------------------------------------
# 5. gerente_callback chamado só para os kinds corretos
# ---------------------------------------------------------------------------


async def test_gerente_callback_chamado_para_kinds_gerente() -> None:
    store = InMemoryStore()
    chamados: list[FailureKind] = []

    async def callback(falha: FalhaPorAssinatura) -> None:
        chamados.append(falha.kind)

    candidatos = [
        FalhaPorAssinatura(
            kind=FailureKind.cap_de_tokens, contagem=4, exemplos=[_dl(1, "rate limit")]
        ),
        FalhaPorAssinatura(
            kind=FailureKind.worktree_colisao, contagem=3, exemplos=[_dl(2, "worktree")]
        ),
        FalhaPorAssinatura(
            kind=FailureKind.diff_vazio, contagem=5, exemplos=[_dl(3, "empty diff")]
        ),
    ]
    gh = _FakeGithub()
    await emitir_tarefas_postmortem(
        candidatos, gh, "acme/app", store, _TENANT, _JANELA,
        agora=_AGORA, gerente_callback=callback,
    )
    # apenas cap_de_tokens e worktree_colisao disparam o callback
    assert set(chamados) == {FailureKind.cap_de_tokens, FailureKind.worktree_colisao}
    assert FailureKind.diff_vazio not in chamados
