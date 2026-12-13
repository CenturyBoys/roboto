"""Cifra opt-in dos segredos no app_config (RNF3): round-trip, tolerância ao legado, chokepoint.

Prova: sem chave = comportamento de hoje; com chave, valores-segredo são cifrados ao gravar e
decifrados ao ler; valor antigo em claro segue legível (não-quebrante); seal idempotente.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from roboto.orchestrator.secretbox import _PREFIX, SECRET_KEYS, ConfigCipher
from roboto.orchestrator.store import InMemoryStore

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_KEY = Fernet.generate_key().decode()


def test_roundtrip_seal_unseal_recupera_originais() -> None:
    cipher = ConfigCipher(_KEY)
    values = {"GITHUB_API_TOKEN": "ghp_segredo", "OPENROUTER_API_KEY": "or-key"}
    sealed = cipher.seal(values)
    # cada valor-segredo ficou cifrado (prefixado e != do claro)
    for k, v in values.items():
        assert sealed[k].startswith(_PREFIX)
        assert sealed[k] != v
    assert cipher.unseal(sealed) == values


def test_seal_nao_toca_chaves_nao_segredo() -> None:
    cipher = ConfigCipher(_KEY)
    values = {"ROBOTO_ENGINE": "stub", "JIRA_STATUS_MAP": '{"a":"b"}', "GITHUB_API_TOKEN": "x"}
    sealed = cipher.seal(values)
    assert sealed["ROBOTO_ENGINE"] == "stub"
    assert sealed["JIRA_STATUS_MAP"] == '{"a":"b"}'
    assert sealed["GITHUB_API_TOKEN"].startswith(_PREFIX)
    # também confere que a chave de config não é tida como segredo
    assert "ROBOTO_ENGINE" not in SECRET_KEYS


def test_gitlab_token_e_segredo_host_nao() -> None:
    # Trilha Q: GITLAB_TOKEN e GITLAB_WEBHOOK_TOKEN são segredos (cifrados); GITLAB_HOST não é.
    assert "GITLAB_TOKEN" in SECRET_KEYS
    assert "GITLAB_WEBHOOK_TOKEN" in SECRET_KEYS
    assert "GITLAB_HOST" not in SECRET_KEYS
    cipher = ConfigCipher(_KEY)
    sealed = cipher.seal(
        {"GITLAB_TOKEN": "glpat-x", "GITLAB_WEBHOOK_TOKEN": "wh", "GITLAB_HOST": "https://gl.io"}
    )
    assert sealed["GITLAB_TOKEN"].startswith(_PREFIX)
    assert sealed["GITLAB_WEBHOOK_TOKEN"].startswith(_PREFIX)
    assert sealed["GITLAB_HOST"] == "https://gl.io"  # host passa em claro


def test_unseal_tolera_claro_legado() -> None:
    # valor antigo em claro (sem prefixo) deve passar inalterado — não-quebrante ao ligar a chave
    cipher = ConfigCipher(_KEY)
    legado = {"GITHUB_API_TOKEN": "ghp_em_claro", "ROBOTO_ENGINE": "stub"}
    assert cipher.unseal(legado) == legado


def test_seal_idempotente() -> None:
    cipher = ConfigCipher(_KEY)
    once = cipher.seal({"GITHUB_API_TOKEN": "ghp"})
    twice = cipher.seal(once)
    assert twice == once  # valor já cifrado não é cifrado de novo


def test_seal_ignora_valor_vazio() -> None:
    cipher = ConfigCipher(_KEY)
    sealed = cipher.seal({"GITHUB_API_TOKEN": ""})
    assert sealed["GITHUB_API_TOKEN"] == ""  # vazio não cifra (seria ruído)


def test_from_env_sem_chave_e_none() -> None:
    assert ConfigCipher.from_env({}) is None
    assert ConfigCipher.from_env({"ROBOTO_SECRET_KEY": ""}) is None


def test_from_env_com_chave_constroi() -> None:
    cipher = ConfigCipher.from_env({"ROBOTO_SECRET_KEY": _KEY})
    assert isinstance(cipher, ConfigCipher)


def test_chave_malformada_falha_rapido() -> None:
    with pytest.raises(ValueError, match="ROBOTO_SECRET_KEY inválida"):
        ConfigCipher("isto-nao-e-uma-chave-fernet")
    with pytest.raises(ValueError, match="ROBOTO_SECRET_KEY inválida"):
        ConfigCipher.from_env({"ROBOTO_SECRET_KEY": "zzz"})


def test_decifra_com_chave_errada_falha() -> None:
    sealed = ConfigCipher(_KEY).seal({"GITHUB_API_TOKEN": "ghp"})
    outra = ConfigCipher(Fernet.generate_key().decode())
    with pytest.raises(ValueError, match="falha ao decifrar"):
        outra.unseal(sealed)


async def test_store_com_cipher_cifra_no_dict_e_le_em_claro() -> None:
    # chokepoint: o dict/banco guarda cifrado p/ chaves-segredo; o chamador vê claro.
    store = InMemoryStore(cipher=ConfigCipher(_KEY))
    await store.set_app_config({"GITHUB_API_TOKEN": "ghp_x", "ROBOTO_ENGINE": "stub"}, _T0)
    # estado interno (peek): token cifrado, config em claro
    assert store._app_config["GITHUB_API_TOKEN"].startswith(_PREFIX)
    assert store._app_config["GITHUB_API_TOKEN"] != "ghp_x"
    assert store._app_config["ROBOTO_ENGINE"] == "stub"
    # leitura devolve os dois em claro
    got = await store.get_app_config()
    assert got == {"GITHUB_API_TOKEN": "ghp_x", "ROBOTO_ENGINE": "stub"}


async def test_store_sem_cipher_tudo_em_claro() -> None:
    # sem cipher = comportamento de hoje (byte-idêntico): nada cifrado
    store = InMemoryStore()
    await store.set_app_config({"GITHUB_API_TOKEN": "ghp_x", "ROBOTO_ENGINE": "stub"}, _T0)
    assert store._app_config["GITHUB_API_TOKEN"] == "ghp_x"
    assert await store.get_app_config() == {"GITHUB_API_TOKEN": "ghp_x", "ROBOTO_ENGINE": "stub"}
