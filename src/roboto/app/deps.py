"""Scheduling ciente de dependência (Trilha J): detectar "blocked by #N".

Issue que depende de (é bloqueada por) outra NÃO deve entrar em execução antes de a bloqueadora
fechar — senão o fleet coda em cima de algo que ainda não existe (ou dois agentes colidem na mesma
área). Determinístico: parseia o texto da issue (título + corpo) atrás de referências de BLOQUEIO.

Só pega linguagem de **bloqueio/dependência** ("blocked by / bloqueada por / depends on / depende
de #N") — NÃO "relaciona-se a / relates to / refs" (isso é só relacionado, não bloqueia).
"""

from __future__ import annotations

import re

# frase de bloqueio seguida de uma ou mais refs #N (ex.: "bloqueada por #79", "depends on #80").
# Entre a frase e o 1º #N toleramos RUÍDO DE MARKDOWN na MESMA linha (`**`, crase, `>`, `:`, espaço)
# — bug real: "**Depende de:** #281" perdia o #281 porque `\s*:?\s*` não comia o `**`, dropando uma
# dependência REAL em silêncio. Limite curto (≤8 chars, sem `#`/quebra de linha) p/ não inventar
# dependência a partir de prosa ("depende de fazer X antes de mexer no #9" NÃO é bloqueio por #9).
_BLOCK = re.compile(
    r"\b(?:blocked by|bloquead[ao]s? por|depends on|depende d[ea])[^#\n]{0,8}?((?:#\d+[\s,/e]*)+)",
    re.IGNORECASE,
)


def blocked_by(text: str) -> list[int]:
    """Números das issues que BLOQUEIAM esta (dedup, na ordem encontrada). Vazio = nada bloqueia."""
    nums: list[int] = []
    for m in _BLOCK.finditer(text or ""):
        for n in re.findall(r"#(\d+)", m.group(1)):
            if int(n) not in nums:
                nums.append(int(n))
    return nums


# labels que marcam "NÃO-pronta" — o sinal HUMANO/refino que o parser de `#N` não enxerga (ex.: a
# issue depende de uma fundação que nem virou issue, como T1/T2 do breakdown). Tunável por env.
DEFAULT_BLOCKED_LABELS = frozenset({"status:blocked", "blocked"})


def blocking_labels(
    labels: list[str], blocked: frozenset[str] = DEFAULT_BLOCKED_LABELS,
) -> list[str]:
    """Labels de BLOQUEIO presentes na issue (match case-insensitive). Vazio = nenhum bloqueio por
    label. Determinístico: o label é o veredito do humano/refino de que a issue não está pronta —
    captura o que o gate de dependência por `#N` não vê (run #1046: a #286 `status:blocked`)."""
    low = {s.strip().lower() for s in blocked}
    return [lab for lab in labels if lab.strip().lower() in low]


def preserve_links(original_body: str, refined_body: str) -> str:
    """Reinjeta no corpo REFINADO os vínculos (``Parte do épico #N`` e ``Depende de #N``)
    que existiam no ORIGINAL e sumiram. O refino reescreve o corpo inteiro e às vezes solta o
    marcador do épico/deps — e esse marcador É a fonte de verdade do vínculo pai-filha/dependência
    (driver, epic-closing, mapa, Frota leem dele). Sem isto, uma filha refinada DESLIGA do épico
    (bug real: #567/#568 detacharam do #77 após o refino). Guard determinístico no boundary de
    escrita: não confia no modelo lembrar. Idempotente — só acrescenta o que falta."""
    from roboto.app.issue_graph import epic_parents

    faltam_epicos = [n for n in epic_parents(original_body) if n not in epic_parents(refined_body)]
    faltam_deps = [n for n in blocked_by(original_body) if n not in blocked_by(refined_body)]
    if not faltam_epicos and not faltam_deps:
        return refined_body
    linhas = [refined_body.rstrip()]
    for n in faltam_deps:  # deps primeiro (mesma ordem de leitura do gate)
        linhas.append(f"Depende de #{n}.")
    for n in faltam_epicos:
        linhas.append(f"Parte do épico #{n}.")
    return "\n\n".join(linhas) + "\n"
