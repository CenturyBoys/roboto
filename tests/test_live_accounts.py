"""Contas de provedor ao vivo (multi-provedor, trilha O): CRUD + persistência + hot-reload."""

from __future__ import annotations

from datetime import UTC, datetime

from roboto.app.live_accounts import LiveAccounts
from roboto.llm.multi import MultiProviderGateway
from roboto.llm.providers import (
    DEFAULT_ACCOUNT_ID,
    ProviderAccount,
    accounts_from_json,
    default_openrouter_account,
    merge_accounts,
)
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok


def _now() -> datetime:
    return datetime(2026, 11, 27, tzinfo=UTC)


def _fixture() -> tuple[LiveAccounts, MultiProviderGateway, InMemoryStore]:
    store = InMemoryStore()
    registry = merge_accounts(default_openrouter_account("or-key"), [])
    gw = MultiProviderGateway(registry)
    la = LiveAccounts(store, _now, registry, [gw])
    return la, gw, store


async def test_snapshot_so_default_no_inicio_sem_segredo() -> None:
    la, _, _ = _fixture()
    snap = la.snapshot()
    assert len(snap) == 1
    assert snap[0]["id"] == DEFAULT_ACCOUNT_ID
    assert "api_key" not in snap[0] and snap[0]["has_api_key"] is True


async def test_save_cria_conta_persiste_e_hot_reload_no_gateway() -> None:
    la, gw, store = _fixture()
    res = await la.save(
        {"id": "anthropic", "kind": "anthropic_api", "label": "Anthropic", "api_key": "sk-ant-x"}
    )
    assert isinstance(res, Ok)
    # hot-reload: o gateway já conhece a conta nova (sem restart)
    assert gw._accounts["anthropic"].api_key == "sk-ant-x"
    # persistiu no app_config (sem a default) — fonte única
    persisted = accounts_from_json((await store.get_app_config())["PROVIDER_ACCOUNTS"])
    assert [a.id for a in persisted] == ["anthropic"]
    assert persisted[0].api_key == "sk-ant-x"


async def test_save_sem_segredo_preserva_o_atual() -> None:
    la, _, _ = _fixture()
    await la.save({"id": "max", "kind": "anthropic_subscription", "oauth_token": "tok-1"})
    # UI reenvia redacted (sem o token) só p/ trocar o label → segredo não pode sumir
    await la.save({"id": "max", "kind": "anthropic_subscription", "label": "Minha Max"})
    conta = la.get("max")
    assert conta is not None
    assert conta.oauth_token == "tok-1"  # preservado
    assert conta.label == "Minha Max"


async def test_save_parseia_toggle_string_e_bloqueia() -> None:
    la, gw, _ = _fixture()
    await la.save({"id": "openai", "kind": "openai_api", "api_key": "k"})
    # o route coage tudo p/ str → bloqueio chega como "true"
    res = await la.save({"id": "openai", "kind": "openai_api", "blocked": "true"})
    assert isinstance(res, Ok)
    conta = la.get("openai")
    assert conta is not None
    assert conta.blocked is True
    assert conta.api_key == "k"  # segredo preservado (não veio no spec de toggle)
    # bloqueada ainda vai pro registro do sink, mas enabled_* a derruba no roteamento
    assert gw._accounts["openai"].enabled_gateway is False


async def test_save_toggle_ausente_preserva_o_atual() -> None:
    la, _, _ = _fixture()
    await la.save({"id": "openai", "kind": "openai_api", "api_key": "k", "use_gateway": "false"})
    # editar só o label depois NÃO pode religar o papel gateway
    await la.save({"id": "openai", "kind": "openai_api", "label": "OA"})
    conta = la.get("openai")
    assert conta is not None
    assert conta.use_gateway is False  # preservado
    assert conta.label == "OA"


async def test_save_grava_refresh_token_e_expires_da_assinatura() -> None:
    # #455: o login OAuth grava o TRIO (access + refresh + expires). O refresh_token é persistido e
    # NÃO aparece no snapshot público (só a presença).
    la, _, store = _fixture()
    res = await la.save({
        "id": "max", "kind": "anthropic_subscription",
        "oauth_token": "sk-ant-oat01-A", "refresh_token": "sk-ant-ort-R",
        "expires_at_ms": "1700000",
    })
    assert isinstance(res, Ok)
    conta = la.get("max")
    assert conta is not None
    assert conta.oauth_token == "sk-ant-oat01-A"
    assert conta.refresh_token == "sk-ant-ort-R"
    assert conta.expires_at_ms == 1700000
    # persistiu (sobrevive a restart) e o snapshot não vaza o refresh_token
    persisted = accounts_from_json((await store.get_app_config())["PROVIDER_ACCOUNTS"])
    assert persisted[0].refresh_token == "sk-ant-ort-R"
    assert "sk-ant-ort-R" not in str(la.snapshot())


async def test_save_write_back_da_renovacao_atualiza_o_trio() -> None:
    # #455: o auto-refresh grava o access RENOVADO (+ refresh rotacionado + novo expires) de volta —
    # é o mesmo caminho do save. Simula o write-back do loop (como runtime._save_full chama).
    la, _, _ = _fixture()
    await la.save({
        "id": "max", "kind": "anthropic_subscription",
        "oauth_token": "old", "refresh_token": "rt-old", "expires_at_ms": "100",
    })
    await la.save({
        "id": "max", "kind": "anthropic_subscription",
        "oauth_token": "new", "refresh_token": "rt-new", "expires_at_ms": "200",
    })
    conta = la.get("max")
    assert conta is not None
    assert conta.oauth_token == "new"  # o motor lê este por-run
    assert conta.refresh_token == "rt-new" and conta.expires_at_ms == 200


async def test_save_so_access_novo_preserva_refresh_antigo() -> None:
    # back-comp (runtime._save_access): grava só o access — refresh/expires ausentes PRESERVAM
    la, _, _ = _fixture()
    await la.save({
        "id": "max", "kind": "anthropic_subscription",
        "oauth_token": "old", "refresh_token": "rt-keep", "expires_at_ms": "100",
    })
    await la.save({"id": "max", "kind": "anthropic_subscription", "oauth_token": "new"})
    conta = la.get("max")
    assert conta is not None
    assert conta.oauth_token == "new"
    assert conta.refresh_token == "rt-keep" and conta.expires_at_ms == 100  # preservados


async def test_save_recusa_editar_a_default() -> None:
    la, _, _ = _fixture()
    res = await la.save({"id": DEFAULT_ACCOUNT_ID, "kind": "openrouter", "api_key": "x"})
    assert isinstance(res, Err)


async def test_save_recusa_kind_invalido() -> None:
    la, _, _ = _fixture()
    res = await la.save({"id": "x", "kind": "nao_existe"})
    assert isinstance(res, Err)


async def test_delete_remove_e_hot_reload() -> None:
    la, gw, _ = _fixture()
    await la.save({"id": "openai", "kind": "openai_api", "api_key": "k"})
    assert "openai" in gw._accounts
    res = await la.delete("openai")
    assert isinstance(res, Ok)
    assert "openai" not in gw._accounts  # sumiu do gateway também


async def test_delete_recusa_a_default() -> None:
    la, _, _ = _fixture()
    res = await la.delete(DEFAULT_ACCOUNT_ID)
    assert isinstance(res, Err)


async def test_sink_motor_recebe_hot_reload() -> None:
    # um sink genérico (como o ClaudeCodeEngine) recebe o registro atualizado
    store = InMemoryStore()
    registry = merge_accounts(default_openrouter_account("or-key"), [])
    seen: dict[str, dict[str, ProviderAccount]] = {}

    class _Sink:
        def set_accounts(self, accounts: dict[str, ProviderAccount]) -> None:
            seen["last"] = accounts

    la = LiveAccounts(store, _now, registry, [_Sink()])
    await la.save({"id": "anthropic", "kind": "anthropic_api", "api_key": "k"})
    assert "anthropic" in seen["last"]


def test_sanitize_oauth_token_extrai_do_paste_baguncado() -> None:
    from roboto.app.live_accounts import sanitize_oauth_token
    # caso real: operador colou o token grudado com o resto do credentials.json
    raw = 'sk-ant-oat01-ABCdef_123-XYZ","refreshToken":"sk-ant-ort01-OUTRO-TOKEN'
    assert sanitize_oauth_token(raw) == 'sk-ant-oat01-ABCdef_123-XYZ'
    # token limpo passa intacto
    assert sanitize_oauth_token('  sk-ant-oat01-PURO  ') == 'sk-ant-oat01-PURO'
    # aspas em volta somem
    assert sanitize_oauth_token('"sk-ant-oat01-PURO"') == 'sk-ant-oat01-PURO'
    # formato não-Claude (ex.: ChatGPT) passa trimado, sem regressão
    assert sanitize_oauth_token('  outro-formato-xyz  ') == 'outro-formato-xyz'
