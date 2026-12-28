"""release-manifest.yml (ADR-0002, item 4): descreve a release p/ o auto-updater consumir.

Gerado no corte da release (``release.yml``) e anexado ao GitHub Release. Determinístico: deriva os
campos do git (tag anterior, migrations adicionadas) + o digest publicado no GHCR. É o contrato que
o tick de self-update (#501) lê para decidir se/como atualizar.

Política de ``min_compatible`` (v1, conservadora): = ``previous`` — a instância sobe **degrau a
degrau**. Relaxar para "pular até a última release breaking" é follow-up (exige histórico de flags).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import yaml

# SQL destrutivo => fora do expand/contract => rollback inseguro p/ a imagem anterior.
_SQL_DESTRUTIVO = re.compile(
    r"\b(drop\s+(table|column|type|index|schema|constraint)|alter\s+table\s+\w+\s+drop)\b",
    re.IGNORECASE,
)
_SO_MAIOR = re.compile(r"^(\d+)\.\d+\.\d+$")


@dataclass(frozen=True)
class Manifesto:
    """Os campos do ``release-manifest.yml`` (ADR-0002, item 4)."""

    version: str
    image_digest: str
    previous: str
    min_compatible: str
    migrations: list[str]
    breaking: bool
    rollback_safe: bool


def eh_breaking(previous: str, version: str) -> bool:
    """Breaking = o MAJOR do SemVer subiu em relação à release anterior. Sem anterior => não."""
    if not previous:
        return False
    anterior = _SO_MAIOR.match(previous.strip())
    atual = _SO_MAIOR.match(version.strip())
    if anterior is None or atual is None:
        return False
    return int(atual.group(1)) > int(anterior.group(1))


def tem_sql_destrutivo(conteudos_migracoes: list[str]) -> bool:
    """True se QUALQUER migration nova contém DDL destrutivo (drop/alter-drop)."""
    return any(_SQL_DESTRUTIVO.search(conteudo) for conteudo in conteudos_migracoes)


def montar_manifesto(
    *,
    version: str,
    image_digest: str,
    previous: str,
    migrations: list[str],
    conteudos_migracoes: list[str],
    min_compatible: str | None = None,
) -> Manifesto:
    """Monta o manifesto. ``rollback_safe`` só é verdadeiro se NÃO é breaking e NENHUMA migration
    nova é destrutiva (expand/contract). ``min_compatible`` default = ``previous`` (ou a própria
    versão, na primeira release)."""
    breaking = eh_breaking(previous, version)
    rollback_safe = not breaking and not tem_sql_destrutivo(conteudos_migracoes)
    return Manifesto(
        version=version,
        image_digest=image_digest,
        previous=previous,
        min_compatible=min_compatible or previous or version,
        migrations=sorted(migrations),
        breaking=breaking,
        rollback_safe=rollback_safe,
    )


def renderizar_manifesto(manifesto: Manifesto) -> str:
    """Serializa o manifesto em YAML estável (ordem dos campos preservada)."""
    texto: str = yaml.safe_dump(asdict(manifesto), sort_keys=False, allow_unicode=True)
    return texto
