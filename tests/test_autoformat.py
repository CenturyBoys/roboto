"""Auto-format antes do commit (F/B): detecção de prettier + filtro de alvos."""

from __future__ import annotations

import json
from pathlib import Path

from roboto.app.autoformat import (
    autoformat,
    discover_formatter,
    prettier_targets,
    uses_biome,
    uses_prettier,
)


def test_prettier_targets_filtra_por_extensao() -> None:
    alterados = [
        "scripts/check-logs.mjs", "src/a.ts", "README.md", "logo.png",
        "Makefile", "styles.css", "data.bin",
    ]
    alvos = prettier_targets(alterados)
    assert alvos == ["scripts/check-logs.mjs", "src/a.ts", "README.md", "styles.css"]


def test_prettier_targets_dedup() -> None:
    assert prettier_targets(["a.ts", "a.ts", "b.js"]) == ["a.ts", "b.js"]


def test_uses_prettier_por_devdependency(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"devDependencies": {"prettier": "^3.0.0"}}), encoding="utf-8"
    )
    assert uses_prettier(str(tmp_path)) is True


def test_uses_prettier_por_config(tmp_path: Path) -> None:
    (tmp_path / ".prettierrc").write_text("{}", encoding="utf-8")
    assert uses_prettier(str(tmp_path)) is True


def test_uses_prettier_false_sem_sinais(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"name": "x"}), encoding="utf-8")
    assert uses_prettier(str(tmp_path)) is False
    assert uses_prettier(str(tmp_path / "nao-existe")) is False


def test_uses_biome_por_config(tmp_path: Path) -> None:
    (tmp_path / "biome.json").write_text("{}")
    assert uses_biome(str(tmp_path)) is True


def test_uses_biome_por_dependency(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {"@biomejs/biome": "1"}}))
    assert uses_biome(str(tmp_path)) is True


def test_discover_formatter_prettier_vence_biome(tmp_path: Path) -> None:
    (tmp_path / ".prettierrc").write_text("{}")
    (tmp_path / "biome.json").write_text("{}")
    assert discover_formatter(str(tmp_path)) == "prettier"  # precedência prettier


def test_discover_formatter_biome_quando_so_ele(tmp_path: Path) -> None:
    (tmp_path / "biome.json").write_text("{}")
    assert discover_formatter(str(tmp_path)) == "biome"


def test_discover_formatter_nenhum(tmp_path: Path) -> None:
    assert discover_formatter(str(tmp_path)) == ""


async def test_autoformat_noop_sem_prettier(tmp_path: Path) -> None:
    # repo sem prettier → não tenta formatar, devolve [] (best-effort, não levanta)
    (tmp_path / "package.json").write_text(json.dumps({"name": "x"}), encoding="utf-8")
    assert await autoformat(str(tmp_path)) == []


def test_prettier_groups_monorepo(tmp_path: Path) -> None:
    # #228: arquivo em apps/web/ agrupa no workspace (path relativo a ele); raiz fica em ''
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "apps" / "web").mkdir(parents=True)
    (tmp_path / "apps" / "web" / "package.json").write_text("{}")
    from roboto.app.autoformat import prettier_groups

    g = prettier_groups(str(tmp_path), ["apps/web/src/x.ts", "scripts/root.ts"])
    assert g["apps/web"] == ["src/x.ts"]  # workspace: path relativo ao workspace
    assert g[""] == ["scripts/root.ts"]  # raiz (nenhum package.json mais próximo que a raiz)
