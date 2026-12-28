#!/usr/bin/env python3
"""Corte de release (ADR-0002, item 2): consolida `changes/*.yml` -> CHANGELOG + bump SemVer.

Disparado por **humano** (mantém o humano no laço do corte da versão). Consolida de forma
determinística (sem LLM): escreve o bloco no `CHANGELOG.md`, bumpa a versão em `pyproject.toml` e
`src/roboto/__init__.py`, e **apaga** os fragmentos consumidos. Imprime a tag a criar.

Uso:
    python scripts/changeset_release.py [--data AAAA-MM-DD]
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from roboto.app.changeset import consolidar

_RAIZ = Path(__file__).resolve().parent.parent


def main() -> int:
    data = date.today().isoformat()
    if "--data" in sys.argv:
        data = sys.argv[sys.argv.index("--data") + 1]

    resultado = consolidar(
        diretorio_changes=_RAIZ / "changes",
        pyproject=_RAIZ / "pyproject.toml",
        init_py=_RAIZ / "src" / "roboto" / "__init__.py",
        changelog=_RAIZ / "CHANGELOG.md",
        data=data,
    )
    if resultado.is_err:
        print(f"❌ release: {resultado.error}")
        return 1

    nova_versao = resultado.unwrap()
    print(f"✅ release consolidada: v{nova_versao}")
    print(f"   próximo passo: git commit + `git tag v{nova_versao}` (a tag dispara o release.yml).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
