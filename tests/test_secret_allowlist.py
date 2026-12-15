"""Allowlist do secret-scan (H, #455): o humano marca valor/arquivo público como seguro.

Cobre: (1) scan_diff com allowlist libera a Firebase Web key por VALOR (em qualquer arquivo);
(2) allow por PATH (glob) suprime só NAQUELE arquivo, ainda flagando em outro; (3) segredo real
(ghp_) NUNCA é liberado; (4) LiveSecretAllowlist add/remove persiste no app_config + snapshot
redige o valor; (5) add sem value nem path é recusado (400 no route)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from roboto.app.live_secret_allowlist import LiveSecretAllowlist
from roboto.app.secret_scan import scan_diff
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Err, Ok

# Firebase Web API key de FORMA válida (AIza + 35 chars) — pública por design (não é segredo).
_FIREBASE = "AIza" + "B" * 35
_GHP = "ghp_" + "a" * 36
_CFG = "apps/web/src/lib/firebase/config.ts"


def _now() -> datetime:
    return datetime(2026, 12, 15, tzinfo=UTC)


def _allow(store: InMemoryStore, *entries: dict[str, str]) -> LiveSecretAllowlist:
    return LiveSecretAllowlist(store, _now, list(entries))


def test_sem_allowlist_a_firebase_key_ainda_e_flagada() -> None:
    # baseline: o comportamento de hoje (sem allowlist) continua barrando o AIza… (regressão).
    diff = f"+++ b/{_CFG}\n+const apiKey = '{_FIREBASE}'\n"
    findings = scan_diff(diff)
    assert any(f.pattern == "Google API key" for f in findings)


def test_allowlist_por_valor_libera_a_firebase_em_qualquer_arquivo() -> None:
    store = InMemoryStore()
    al = _allow(store, {"value": _FIREBASE, "note": "Firebase Web key — pública"})
    # mesmo valor, dois arquivos diferentes → nenhum vira finding
    diff = (
        f"+++ b/{_CFG}\n+const apiKey = '{_FIREBASE}'\n"
        f"+++ b/apps/web/public/firebase-messaging-sw.js\n+apiKey: '{_FIREBASE}'\n"
    )
    assert scan_diff(diff, al) == []


def test_allowlist_por_path_suprime_so_naquele_arquivo() -> None:
    store = InMemoryStore()
    al = _allow(store, {"path": "apps/web/**/firebase*", "note": "pasta firebase pública"})
    # no arquivo firebase (casa o glob) → liberado; em OUTRO arquivo → ainda flaga.
    diff = (
        f"+++ b/apps/web/src/lib/firebase/config.ts\n+key = '{_FIREBASE}'\n"
        f"+++ b/src/outro.ts\n+key = '{_FIREBASE}'\n"
    )
    findings = scan_diff(diff, al)
    assert len(findings) == 1  # só o de src/outro.ts sobrou


def test_value_allow_so_libera_o_valor_exato_nao_outros_segredos() -> None:
    # allow SÓ por valor (Firebase): um ghp_ real em QUALQUER arquivo continua bloqueando — o
    # value-allow libera o literal EXATO, nunca "tudo que parece segredo".
    store = InMemoryStore()
    al_value = _allow(store, {"value": _FIREBASE})
    diff = f"+++ b/src/x.ts\n+token = '{_GHP}'\n"
    assert any(f.pattern == "GitHub token" for f in scan_diff(diff, al_value))
    # e no arquivo config.ts (não coberto por path aqui), o ghp_ também bloqueia
    diff2 = f"+++ b/apps/web/src/lib/firebase/config.ts\n+token = '{_GHP}'\n"
    assert any(f.pattern == "GitHub token" for f in scan_diff(diff2, al_value))


def test_arquivo_nao_allowlistado_sempre_bloqueia() -> None:
    # guardrail: arquivo FORA da allowlist (nem value nem path casam) nunca é enfraquecido.
    store = InMemoryStore()
    al = _allow(store, {"path": "apps/web/**/firebase*"})
    diff = f"+++ b/src/segredos.ts\n+key = '{_FIREBASE}'\n+tok = '{_GHP}'\n"
    patterns = {f.pattern for f in scan_diff(diff, al)}
    assert "Google API key" in patterns and "GitHub token" in patterns


async def test_add_persiste_no_app_config_e_snapshot_redige_o_valor() -> None:
    store = InMemoryStore()
    al = _allow(store)
    res = await al.add({"value": _FIREBASE, "note": "Firebase Web key — pública por design"})
    assert isinstance(res, Ok)
    snap = al.snapshot()
    assert len(snap) == 1
    # o valor NUNCA aparece inteiro na UI — só redigido
    assert snap[0]["value_redacted"] != _FIREBASE
    assert _FIREBASE not in str(snap[0]["value_redacted"])
    assert snap[0]["has_value"] is True
    # persistiu no app_config (JSON list) com o valor cru (público, aceitável) p/ o scan comparar
    stored = json.loads((await store.get_app_config())["SECRET_SCAN_ALLOWLIST"])
    assert stored == [
        {"value": _FIREBASE, "path": "", "note": "Firebase Web key — pública por design"}
    ]


async def test_add_sem_value_nem_path_recusa() -> None:
    store = InMemoryStore()
    al = _allow(store)
    res = await al.add({"note": "só uma nota"})
    assert isinstance(res, Err)


async def test_remove_persiste_e_e_idempotente_por_id() -> None:
    store = InMemoryStore()
    al = _allow(store)
    added = await al.add({"path": "apps/web/**/firebase*", "note": "x"})
    assert isinstance(added, Ok)
    entry_id = str(added.value[0]["id"])
    # re-adicionar a MESMA regra não duplica (id estável)
    await al.add({"path": "apps/web/**/firebase*", "note": "x"})
    assert len(al.snapshot()) == 1
    res = await al.remove(entry_id)
    assert isinstance(res, Ok)
    assert al.snapshot() == []
    assert json.loads((await store.get_app_config())["SECRET_SCAN_ALLOWLIST"]) == []


async def test_from_config_vazio_ou_malformado_vira_allowlist_vazia() -> None:
    store = InMemoryStore()
    assert LiveSecretAllowlist.from_config(store, _now, {}).snapshot() == []
    malformed = LiveSecretAllowlist.from_config(store, _now, {"SECRET_SCAN_ALLOWLIST": "{"})
    assert malformed.snapshot() == []
    al = LiveSecretAllowlist.from_config(
        store, _now, {"SECRET_SCAN_ALLOWLIST": json.dumps([{"value": _FIREBASE, "note": "x"}])}
    )
    assert al.allows(_FIREBASE, "qualquer.ts") is True
