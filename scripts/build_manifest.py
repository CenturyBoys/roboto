#!/usr/bin/env python3
"""Gera o release-manifest.yml (ADR-0002, item 4) no corte da release.

Deriva os campos do git (tag anterior + migrations adicionadas) e do digest publicado no GHCR
(passado por `--digest`, vem do job de build do release.yml). Determinístico.

Uso:
    python scripts/build_manifest.py --version 1.2.0 --digest sha256:... [--out release-manifest.yml]
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from roboto.app.release_manifest import montar_manifesto, renderizar_manifesto

_RAIZ = Path(__file__).resolve().parent.parent
_MIGRATIONS = _RAIZ / "migrations"


def _tag_anterior(versao: str) -> str:
    """A tag de versão imediatamente ANTERIOR a `vVERSAO` (vazio se for a primeira)."""
    saida = subprocess.run(
        ["git", "tag", "--list", "v*", "--sort=-v:refname"],
        capture_output=True, text=True, check=False,
    ).stdout
    tags = [linha.strip() for linha in saida.splitlines() if linha.strip()]
    alvo = f"v{versao}"
    if alvo in tags:
        posterior = tags[tags.index(alvo) + 1 :]
        return posterior[0].lstrip("v") if posterior else ""
    return tags[0].lstrip("v") if tags else ""


def _migrations_novas(previous: str) -> list[str]:
    """Migrations adicionadas desde a tag anterior (todas, se for a primeira release)."""
    if not previous:
        return sorted(p.name for p in _MIGRATIONS.glob("*.sql"))
    saida = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=A", f"v{previous}..HEAD", "--", "migrations/"],
        capture_output=True, text=True, check=False,
    ).stdout
    return sorted(Path(linha).name for linha in saida.splitlines() if linha.strip())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--out", default=str(_RAIZ / "release-manifest.yml"))
    args = parser.parse_args()

    previous = _tag_anterior(args.version)
    nomes = _migrations_novas(previous)
    conteudos = [(_MIGRATIONS / nome).read_text(encoding="utf-8") for nome in nomes
                 if (_MIGRATIONS / nome).exists()]

    manifesto = montar_manifesto(
        version=args.version,
        image_digest=args.digest,
        previous=previous,
        migrations=nomes,
        conteudos_migracoes=conteudos,
    )
    Path(args.out).write_text(renderizar_manifesto(manifesto), encoding="utf-8")
    print(f"✅ manifesto: v{args.version} (previous={previous or '—'}, "
          f"breaking={manifesto.breaking}, rollback_safe={manifesto.rollback_safe}) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
