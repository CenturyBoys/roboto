"""Gate SELETIVO de ação destrutiva na sessão de resolução (co-piloto, trilha O).

A sessão de resolução é PODEROSA de propósito — pode consolidar/organizar issues via `gh` (criar a
canônica, comentar, fechar as antigas). Não queremos LIMITAR isso. Queremos só uma GARANTIA: antes
de uma ação DESTRUTIVA/em lote (fechar/editar/deletar issue, mexer no git/fs), o motor PERGUNTA
("vou fechar #X, #Y e criar #Z — confirma?") e só executa com o OK humano.

Este módulo é o detector PURO (testável sem SDK): dado (tool, args) diz se a ação é destrutiva e
devolve um resumo legível. Leitura e CRIAÇÃO (gh issue view/list/create/comment) fluem livres — só
o que muda/remove estado existente passa pelo gate. O copiloto liga isto ao `can_use_tool` +
`approval_gate` (interação D24: o humano confirma no chat).
"""

from __future__ import annotations

import re

# Comandos que MUDAM/REMOVEM estado de forma destrutiva ou em lote → exigem confirmação. NÃO inclui
# criar/comentar/ver/listar (organização aditiva flui). `gh issue edit` entra: muda corpo/labels.
_DESTRUCTIVE = re.compile(
    r"\bgh\s+issue\s+(?:close|delete|edit|transfer|lock|unlock|reopen|pin|unpin)\b"
    r"|\bgh\s+pr\s+(?:close|merge|edit|revert)\b"
    r"|\bgh\s+(?:label|release)\s+delete\b"
    r"|\bgh\s+api\b[^\n]*(?:-X|--method)[=\s]+(?:DELETE|PATCH|PUT)\b"
    r"|\bgit\s+(?:push|reset\s+--hard|rebase|branch\s+-D|clean\s+-|checkout\s+--)"
    r"|\brm\s+-[a-zA-Z]*[rf]",
    re.IGNORECASE,
)


def is_destructive(tool_name: str, tool_input: dict[str, object]) -> tuple[bool, str]:
    """(destrutivo?, resumo). Só olha `Bash` — é onde gh/git/rm vivem; Read/Grep/Glob e a criação
    de issue não disparam o gate. Resumo = o comando (recortado) pro 'vou rodar X — confirma?'."""
    if tool_name != "Bash":
        return False, ""
    cmd = str((tool_input or {}).get("command", "")).strip()
    if _DESTRUCTIVE.search(cmd):
        return True, cmd[:300]
    return False, ""
