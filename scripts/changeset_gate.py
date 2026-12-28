#!/usr/bin/env python3
"""Changeset gate (ADR-0002, item 2): PR sem fragmento de changelog -> CI vermelho.

Determinístico, barato, bloqueante no CI (espelha o `doc_guard`). Exige que o PR adicione/altere ao
menos um fragmento em `changes/*.yml`, e valida que todos os fragmentos presentes são bem-formados.
Escape consciente: `[skip-changelog]` no título do PR (env `PR_TITLE`) — para PRs que realmente não
pedem nota (ex.: revert de merge, release cut).

Uso:
    python scripts/changeset_gate.py [<base_ref>]   # default: origin/main
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from roboto.app.changeset import parse_fragmento

_RAIZ = Path(__file__).resolve().parent.parent
_CHANGES = _RAIZ / "changes"


def _arquivos_alterados(base: str) -> list[str]:
    saida = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        capture_output=True, text=True, check=False,
    ).stdout
    return [linha.strip() for linha in saida.splitlines() if linha.strip()]


def _eh_fragmento(caminho: str) -> bool:
    return caminho.startswith("changes/") and caminho.endswith(".yml")


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "origin/main"

    if "[skip-changelog]" in os.environ.get("PR_TITLE", ""):
        print("changeset-gate: pulado ([skip-changelog] no título).")
        return 0

    fragmentos_no_pr = [f for f in _arquivos_alterados(base) if _eh_fragmento(f)]
    if not fragmentos_no_pr:
        print("❌ changeset-gate: o PR não adiciona nenhum fragmento em `changes/*.yml`.")
        print(
            "\nAdicione `changes/<slug>.yml` com a mudança (type/bump/note/breaking) — ver\n"
            "`changes/README.md`. Se o PR não pede nota, use `[skip-changelog]` no título."
        )
        return 1

    # valida o formato de TODOS os fragmentos presentes (pega YAML quebrado / campo faltando no PR).
    for arquivo in sorted(_CHANGES.glob("*.yml")):
        resultado = parse_fragmento(arquivo.read_text(encoding="utf-8"), arquivo.name)
        if resultado.is_err:
            print(f"❌ changeset-gate: fragmento inválido — {resultado.error}")
            return 1

    print(f"✅ changeset-gate: ok ({len(fragmentos_no_pr)} fragmento(s) no PR).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
