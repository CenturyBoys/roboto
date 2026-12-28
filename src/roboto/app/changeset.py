"""Changeset (ADR-0002, item 2): fragmento YAML por PR + consolidação no corte da release.

Cada PR deposita um fragmento em ``changes/<slug>.yml`` descrevendo a mudança human-facing. No corte
da release os fragmentos são consolidados — de forma **determinística, sem LLM** — num bloco de
``CHANGELOG.md`` e num **bump SemVer** da versão. O gate de CI (``scripts/changeset_gate.py``) exige
o fragmento; a consolidação (``scripts/changeset_release.py``) é disparada por humano.

Formato do fragmento::

    type: feat          # tipo Conventional Commit (feat/fix/docs/…)
    bump: minor         # patch | minor | major
    note: nota curta    # frase human-facing (pt-BR) que vai pro CHANGELOG
    breaking: false     # opcional; true força bump major
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from roboto.result import Err, Ok, Result

# precedência de bump: o consolidado é o MAIOR entre os fragmentos (breaking força major).
_PESO_BUMP = {"patch": 0, "minor": 1, "major": 2}
# tipos aceitos — espelha os tipos do hook commit-msg (AGENTS.md § Git).
_TIPOS_VALIDOS = frozenset(
    {"feat", "fix", "docs", "refactor", "chore", "test", "ci", "perf", "build", "style", "revert"}
)
# rótulo human-facing (pt-BR) de cada seção do CHANGELOG, por tipo.
_SECAO_POR_TIPO = {
    "feat": "Adicionado",
    "fix": "Corrigido",
    "perf": "Performance",
    "refactor": "Refatoração",
    "docs": "Documentação",
    "build": "Build",
    "ci": "CI",
    "chore": "Manutenção",
    "test": "Testes",
    "style": "Estilo",
    "revert": "Revertido",
}
_VERSAO_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class Fragmento:
    """Uma mudança human-facing declarada num PR (um arquivo em ``changes/``)."""

    tipo: str
    bump: str
    nota: str
    breaking: bool = False


def parse_fragmento(texto: str, origem: str) -> Result[Fragmento, str]:
    """Interpreta o YAML de UM fragmento. ``origem`` é o nome do arquivo (p/ a mensagem de erro)."""
    try:
        dados = yaml.safe_load(texto)
    except yaml.YAMLError as erro:
        return Err(f"{origem}: YAML inválido ({erro})")
    if not isinstance(dados, dict):
        return Err(f"{origem}: o fragmento deve ser um mapa YAML (type/bump/note/breaking)")
    tipo = dados.get("type")
    bump = dados.get("bump")
    nota = dados.get("note")
    breaking = bool(dados.get("breaking", False))
    if tipo not in _TIPOS_VALIDOS:
        return Err(f"{origem}: type '{tipo}' inválido (use um de {sorted(_TIPOS_VALIDOS)})")
    if bump not in _PESO_BUMP:
        return Err(f"{origem}: bump '{bump}' inválido (patch|minor|major)")
    if not isinstance(nota, str) or not nota.strip():
        return Err(f"{origem}: note obrigatória (frase human-facing em pt-BR)")
    return Ok(Fragmento(tipo=tipo, bump=bump, nota=nota.strip(), breaking=breaking))


def carregar_fragmentos(diretorio: Path) -> Result[list[Fragmento], str]:
    """Carrega todos os ``*.yml`` de ``diretorio`` (ordenados). O primeiro inválido aborta (Err)."""
    fragmentos: list[Fragmento] = []
    for arquivo in sorted(diretorio.glob("*.yml")):
        resultado = parse_fragmento(arquivo.read_text(encoding="utf-8"), arquivo.name)
        if isinstance(resultado, Err):
            return Err(resultado.error)
        fragmentos.append(resultado.value)
    return Ok(fragmentos)


def bump_consolidado(fragmentos: list[Fragmento]) -> str:
    """O bump da release = o MAIOR entre os fragmentos; qualquer ``breaking`` força major.

    Pré-condição: ``fragmentos`` não-vazio (a consolidação garante isso antes de chamar)."""
    if any(fragmento.breaking for fragmento in fragmentos):
        return "major"
    return max((fragmento.bump for fragmento in fragmentos), key=lambda bump: _PESO_BUMP[bump])


def proxima_versao(atual: str, bump: str) -> Result[str, str]:
    """Aplica o ``bump`` SemVer sobre ``atual`` (``MAJOR.MINOR.PATCH``)."""
    casado = _VERSAO_SEMVER.match(atual.strip())
    if casado is None:
        return Err(f"versão atual '{atual}' não é SemVer (MAJOR.MINOR.PATCH)")
    maior, menor, correcao = (int(parte) for parte in casado.groups())
    if bump == "major":
        return Ok(f"{maior + 1}.0.0")
    if bump == "minor":
        return Ok(f"{maior}.{menor + 1}.0")
    if bump == "patch":
        return Ok(f"{maior}.{menor}.{correcao + 1}")
    return Err(f"bump '{bump}' inválido (patch|minor|major)")


def renderizar_changelog(versao: str, fragmentos: list[Fragmento], data: str) -> str:
    """Renderiza o bloco Markdown de UMA release (estilo Keep a Changelog), agrupado por tipo."""
    linhas = [f"## [{versao}] - {data}", ""]
    if any(fragmento.breaking for fragmento in fragmentos):
        linhas += ["> ⚠️ **BREAKING** — esta release tem mudança incompatível.", ""]
    for tipo, rotulo in _SECAO_POR_TIPO.items():
        do_tipo = [fragmento for fragmento in fragmentos if fragmento.tipo == tipo]
        if not do_tipo:
            continue
        linhas.append(f"### {rotulo}")
        for fragmento in do_tipo:
            marca = "⚠️ " if fragmento.breaking else ""
            linhas.append(f"- {marca}{fragmento.nota}")
        linhas.append("")
    return "\n".join(linhas).rstrip() + "\n"


_VERSAO_PYPROJECT = re.compile(r'^(version\s*=\s*)"[^"]+"', re.MULTILINE)
_VERSAO_INIT = re.compile(r'^(__version__\s*=\s*)"[^"]+"', re.MULTILINE)
_CABECALHO_CHANGELOG = "# Changelog\n\nReleases notáveis — formato derivado de `changes/`.\n"


def ler_versao_pyproject(texto: str) -> Result[str, str]:
    """Lê o ``version = "x.y.z"`` da seção ``[project]`` do pyproject (fonte única da versão)."""
    casado = _VERSAO_PYPROJECT.search(texto)
    if casado is None:
        return Err("pyproject.toml sem linha `version = \"...\"`")
    valor = re.search(r'"([^"]+)"', casado.group(0))
    return Ok(valor.group(1)) if valor else Err("pyproject.toml: versão ilegível")


def _trocar_versao(texto: str, padrao: re.Pattern[str], nova: str) -> str:
    return padrao.sub(rf'\g<1>"{nova}"', texto, count=1)


def consolidar(
    diretorio_changes: Path,
    pyproject: Path,
    init_py: Path,
    changelog: Path,
    data: str,
) -> Result[str, str]:
    """Corta a release: consolida os fragmentos num CHANGELOG, bumpa a versão em pyproject + init
    e **apaga** os fragmentos consumidos. Devolve ``Ok(nova_versao)``. Determinístico, sem LLM."""
    carregados = carregar_fragmentos(diretorio_changes)
    if isinstance(carregados, Err):
        return Err(carregados.error)
    fragmentos = carregados.value
    if not fragmentos:
        return Err(f"nenhum fragmento em {diretorio_changes}/ — nada a liberar")

    texto_pyproject = pyproject.read_text(encoding="utf-8")
    versao_atual = ler_versao_pyproject(texto_pyproject)
    if isinstance(versao_atual, Err):
        return Err(versao_atual.error)
    proxima = proxima_versao(versao_atual.value, bump_consolidado(fragmentos))
    if isinstance(proxima, Err):
        return Err(proxima.error)
    nova_versao = proxima.value

    bloco = renderizar_changelog(nova_versao, fragmentos, data)
    anterior = changelog.read_text(encoding="utf-8") if changelog.exists() else _CABECALHO_CHANGELOG
    corpo = (
        anterior[len(_CABECALHO_CHANGELOG) :]
        if anterior.startswith(_CABECALHO_CHANGELOG)
        else ""
    )
    changelog.write_text(_CABECALHO_CHANGELOG + "\n" + bloco + corpo, encoding="utf-8")

    pyproject.write_text(
        _trocar_versao(texto_pyproject, _VERSAO_PYPROJECT, nova_versao), encoding="utf-8"
    )
    init_py.write_text(
        _trocar_versao(init_py.read_text(encoding="utf-8"), _VERSAO_INIT, nova_versao),
        encoding="utf-8",
    )
    for arquivo in diretorio_changes.glob("*.yml"):
        arquivo.unlink()
    return Ok(nova_versao)
