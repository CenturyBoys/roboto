"""Builder de URLs de DISPLAY por code forge (Trilha Q, Q6).

Funções PURAS (sem I/O, sem ``Result`` — só string) que montam a URL web de um PR/MR e de uma
issue conforme o forge ativo. Substituem o ``https://github.com/...`` cravado nos call-sites.

INVARIANTE: com ``forge="github"`` e ``host`` vazio, a string é BYTE-IDÊNTICA à de hoje
(``https://github.com/{repo}/pull/{n}`` e ``.../issues/{n}``).

Forges conhecidos:
- ``github`` → ``.../{repo}/pull/{n}`` · ``.../{repo}/issues/{n}`` (default host ``github.com``);
- ``gitlab`` → ``.../{repo}/-/merge_requests/{n}`` · ``.../{repo}/-/issues/{n}`` (default
  ``gitlab.com``). Os prefixos ``/-/merge_requests/`` e ``/-/issues/`` são as rotas web canônicas
  do GitLab (ex.: ``gitlab.com/gitlab-org/gitlab/-/merge_requests/123``).

O ``host`` (de ``config.forge_host`` / ``GITLAB_HOST``) pode vir como ``gitlab.acme.com`` OU já com
esquema (``https://gitlab.acme.com``); ``_normalize_host`` não duplica o ``https://``.
"""

from __future__ import annotations

_DEFAULT_HOST = {"github": "github.com", "gitlab": "gitlab.com"}
_KNOWN = tuple(_DEFAULT_HOST)


def _normalize_host(forge: str, host: str) -> str:
    """Resolve a base ``https://<host>`` sem duplicar o esquema.

    - ``host`` vazio → default do forge (``github.com`` / ``gitlab.com``) com ``https://``;
    - ``host`` já com esquema (``https://`` / ``http://``) → usa como está (sem barra final);
    - ``host`` nu (``gitlab.acme.com``) → prefixa ``https://``.
    """
    raw = (host or _DEFAULT_HOST[forge]).strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        return raw
    return f"https://{raw}"


def pr_url(forge: str, repo: str, number: int, *, host: str = "") -> str:
    """URL web do PR/MR ``number`` em ``repo`` no ``forge`` (host-aware)."""
    if forge not in _DEFAULT_HOST:
        raise ValueError(f"forge desconhecido: {forge!r} (conhecidos: {list(_KNOWN)})")
    base = _normalize_host(forge, host)
    if forge == "gitlab":
        return f"{base}/{repo}/-/merge_requests/{number}"
    return f"{base}/{repo}/pull/{number}"


def issue_url(forge: str, repo: str, number: int, *, host: str = "") -> str:
    """URL web da issue ``number`` em ``repo`` no ``forge`` (host-aware)."""
    if forge not in _DEFAULT_HOST:
        raise ValueError(f"forge desconhecido: {forge!r} (conhecidos: {list(_KNOWN)})")
    base = _normalize_host(forge, host)
    if forge == "gitlab":
        return f"{base}/{repo}/-/issues/{number}"
    return f"{base}/{repo}/issues/{number}"
