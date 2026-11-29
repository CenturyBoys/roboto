"""Corte da query de full-text (evita 'tsquery is too complex' no recall da memória)."""

from __future__ import annotations

from roboto.orchestrator.pg_store import bound_fts_query


def test_corta_a_max_termos() -> None:
    query = " ".join(f"palavra{i}" for i in range(200))
    out = bound_fts_query(query, max_terms=50)
    assert len(out.split()) == 50
    assert out.split()[0] == "palavra0"  # mantém os primeiros (mais relevantes)


def test_curta_passa_intacta() -> None:
    assert bound_fts_query("sorteio de chave") == "sorteio de chave"


def test_normaliza_espacos() -> None:
    # quebras/espaços múltiplos viram 1 espaço (split/join) — tsquery limpo
    assert bound_fts_query("  a\n\n  b   c ") == "a b c"
