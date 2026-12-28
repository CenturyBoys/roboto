"""Testes do changeset (#498, app.changeset): parse, bump, versão, changelog, consolidação."""

from __future__ import annotations

from pathlib import Path

from roboto.app.changeset import (
    Fragmento,
    bump_consolidado,
    consolidar,
    ler_versao_pyproject,
    parse_fragmento,
    proxima_versao,
    renderizar_changelog,
)


def test_parse_fragmento_valido() -> None:
    resultado = parse_fragmento(
        "type: feat\nbump: minor\nnote: faz X\nbreaking: false\n", "x.yml"
    )
    assert resultado.is_ok
    assert resultado.unwrap() == Fragmento(tipo="feat", bump="minor", nota="faz X", breaking=False)


def test_parse_fragmento_tipo_invalido() -> None:
    resultado = parse_fragmento("type: banana\nbump: patch\nnote: n\n", "x.yml")
    assert resultado.is_err
    assert "type" in resultado.error


def test_parse_fragmento_bump_invalido() -> None:
    resultado = parse_fragmento("type: fix\nbump: enorme\nnote: n\n", "x.yml")
    assert resultado.is_err
    assert "bump" in resultado.error


def test_parse_fragmento_note_faltando() -> None:
    resultado = parse_fragmento("type: fix\nbump: patch\n", "x.yml")
    assert resultado.is_err
    assert "note" in resultado.error


def test_parse_fragmento_nao_mapa() -> None:
    assert parse_fragmento("- isto\n- é lista\n", "x.yml").is_err


def test_bump_consolidado_pega_o_maior() -> None:
    frags = [
        Fragmento(tipo="fix", bump="patch", nota="a"),
        Fragmento(tipo="feat", bump="minor", nota="b"),
    ]
    assert bump_consolidado(frags) == "minor"


def test_bump_consolidado_breaking_forca_major() -> None:
    frags = [Fragmento(tipo="fix", bump="patch", nota="a", breaking=True)]
    assert bump_consolidado(frags) == "major"


def test_proxima_versao() -> None:
    assert proxima_versao("0.0.1", "patch").unwrap() == "0.0.2"
    assert proxima_versao("0.0.1", "minor").unwrap() == "0.1.0"
    assert proxima_versao("0.4.9", "major").unwrap() == "1.0.0"


def test_proxima_versao_atual_invalida() -> None:
    assert proxima_versao("v1.2", "patch").is_err


def test_renderizar_changelog_agrupa_por_tipo() -> None:
    frags = [
        Fragmento(tipo="feat", bump="minor", nota="nova tela"),
        Fragmento(tipo="fix", bump="patch", nota="corrige boot"),
    ]
    saida = renderizar_changelog("0.1.0", frags, "2026-12-28")
    assert "## [0.1.0] - 2026-12-28" in saida
    assert "### Adicionado" in saida
    assert "- nova tela" in saida
    assert "### Corrigido" in saida
    assert "- corrige boot" in saida


def test_renderizar_changelog_marca_breaking() -> None:
    frags = [Fragmento(tipo="feat", bump="major", nota="muda API", breaking=True)]
    saida = renderizar_changelog("1.0.0", frags, "2026-12-28")
    assert "BREAKING" in saida
    assert "⚠️ muda API" in saida


def test_ler_versao_pyproject() -> None:
    texto = '[project]\nname = "roboto"\nversion = "0.3.2"\n'
    assert ler_versao_pyproject(texto).unwrap() == "0.3.2"


def test_ler_versao_pyproject_ausente() -> None:
    assert ler_versao_pyproject('[project]\nname = "roboto"\n').is_err


def _preparar_repo(tmp_path: Path, *fragmentos: str) -> dict[str, Path]:
    changes = tmp_path / "changes"
    changes.mkdir()
    for indice, conteudo in enumerate(fragmentos):
        (changes / f"{indice}.yml").write_text(conteudo, encoding="utf-8")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "roboto"\nversion = "0.0.1"\n', encoding="utf-8")
    init_py = tmp_path / "__init__.py"
    init_py.write_text('"""roboto."""\n\n__version__ = "0.0.1"\n', encoding="utf-8")
    changelog = tmp_path / "CHANGELOG.md"
    return {
        "changes": changes,
        "pyproject": pyproject,
        "init": init_py,
        "changelog": changelog,
    }


def test_consolidar_bumpa_tudo_e_limpa(tmp_path: Path) -> None:
    caminhos = _preparar_repo(
        tmp_path,
        "type: feat\nbump: minor\nnote: faz X\n",
        "type: fix\nbump: patch\nnote: corrige Y\n",
    )
    resultado = consolidar(
        caminhos["changes"], caminhos["pyproject"], caminhos["init"],
        caminhos["changelog"], data="2026-12-28",
    )
    assert resultado.is_ok
    assert resultado.unwrap() == "0.1.0"  # maior bump = minor sobre 0.0.1
    assert 'version = "0.1.0"' in caminhos["pyproject"].read_text(encoding="utf-8")
    assert '__version__ = "0.1.0"' in caminhos["init"].read_text(encoding="utf-8")
    changelog = caminhos["changelog"].read_text(encoding="utf-8")
    assert "## [0.1.0] - 2026-12-28" in changelog
    assert "faz X" in changelog and "corrige Y" in changelog
    assert list(caminhos["changes"].glob("*.yml")) == []  # fragmentos consumidos


def test_consolidar_sem_fragmentos_erra(tmp_path: Path) -> None:
    caminhos = _preparar_repo(tmp_path)
    resultado = consolidar(
        caminhos["changes"], caminhos["pyproject"], caminhos["init"],
        caminhos["changelog"], data="2026-12-28",
    )
    assert resultado.is_err


def test_consolidar_preserva_releases_anteriores(tmp_path: Path) -> None:
    caminhos = _preparar_repo(tmp_path, "type: fix\nbump: patch\nnote: corrige Z\n")
    consolidar(
        caminhos["changes"], caminhos["pyproject"], caminhos["init"],
        caminhos["changelog"], data="2026-12-28",
    )
    (caminhos["changes"] / "novo.yml").write_text(
        "type: feat\nbump: minor\nnote: recurso novo\n", encoding="utf-8"
    )
    consolidar(
        caminhos["changes"], caminhos["pyproject"], caminhos["init"],
        caminhos["changelog"], data="2026-12-29",
    )
    changelog = caminhos["changelog"].read_text(encoding="utf-8")
    assert "corrige Z" in changelog and "recurso novo" in changelog  # ambas releases no histórico
    assert changelog.count("# Changelog") == 1  # cabeçalho não duplica