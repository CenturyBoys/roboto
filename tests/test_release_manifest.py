"""Testes do release-manifest (#500, app.release_manifest): breaking, SQL destrutivo, montagem."""

from __future__ import annotations

import yaml

from roboto.app.release_manifest import (
    Manifesto,
    eh_breaking,
    montar_manifesto,
    renderizar_manifesto,
    tem_sql_destrutivo,
)


def test_eh_breaking_major_sobe() -> None:
    assert eh_breaking("0.9.0", "1.0.0") is True


def test_nao_breaking_minor_ou_patch() -> None:
    assert eh_breaking("0.1.0", "0.2.0") is False
    assert eh_breaking("1.2.3", "1.2.4") is False


def test_primeira_release_nao_eh_breaking() -> None:
    assert eh_breaking("", "1.0.0") is False


def test_sql_destrutivo_detecta_drop() -> None:
    assert tem_sql_destrutivo(["DROP TABLE antigos;"]) is True
    assert tem_sql_destrutivo(["alter table x drop column y;"]) is True


def test_sql_aditivo_nao_eh_destrutivo() -> None:
    aditivas = ["CREATE TABLE novo (id int);", "ALTER TABLE x ADD COLUMN z text;"]
    assert tem_sql_destrutivo(aditivas) is False


def test_manifesto_aditivo_eh_rollback_safe() -> None:
    manifesto = montar_manifesto(
        version="0.2.0",
        image_digest="sha256:abc",
        previous="0.1.0",
        migrations=["0011_x.sql"],
        conteudos_migracoes=["ALTER TABLE x ADD COLUMN z text;"],
    )
    assert manifesto.rollback_safe is True
    assert manifesto.breaking is False
    assert manifesto.min_compatible == "0.1.0"  # default = previous


def test_manifesto_breaking_nao_eh_rollback_safe() -> None:
    manifesto = montar_manifesto(
        version="1.0.0",
        image_digest="sha256:abc",
        previous="0.9.0",
        migrations=[],
        conteudos_migracoes=[],
    )
    assert manifesto.breaking is True
    assert manifesto.rollback_safe is False


def test_manifesto_migration_destrutiva_nao_eh_rollback_safe() -> None:
    manifesto = montar_manifesto(
        version="0.3.0",
        image_digest="sha256:abc",
        previous="0.2.0",
        migrations=["0012_dropa.sql"],
        conteudos_migracoes=["DROP COLUMN legado;"],
    )
    assert manifesto.rollback_safe is False


def test_manifesto_primeira_release() -> None:
    manifesto = montar_manifesto(
        version="0.1.0",
        image_digest="sha256:abc",
        previous="",
        migrations=["0001_init.sql"],
        conteudos_migracoes=["CREATE TABLE a (id int);"],
    )
    assert manifesto.min_compatible == "0.1.0"  # sem anterior => a própria versão
    assert manifesto.breaking is False


def test_renderizar_manifesto_roundtrip() -> None:
    manifesto = Manifesto(
        version="0.2.0",
        image_digest="sha256:abc",
        previous="0.1.0",
        min_compatible="0.1.0",
        migrations=["0011_x.sql"],
        breaking=False,
        rollback_safe=True,
    )
    texto = renderizar_manifesto(manifesto)
    assert texto.splitlines()[0].startswith("version:")  # ordem preservada (version 1º)
    recarregado = yaml.safe_load(texto)
    assert recarregado["image_digest"] == "sha256:abc"
    assert recarregado["rollback_safe"] is True
    assert recarregado["migrations"] == ["0011_x.sql"]
