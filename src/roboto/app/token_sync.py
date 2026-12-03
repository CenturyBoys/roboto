"""Auto-refresh do token de assinatura (trilha O): o CLI do host mantém o
`~/.claude/.credentials.json` fresco (renova via refreshToken antes de vencer). Montamos o arquivo
no container (read-only) e um tick lê o `accessToken`; se mudou, atualiza a conta no motor via
hot-reload (sem restart). Aqui vive só o PARSE (puro, testável sem I/O do daemon)."""

from __future__ import annotations

import json
from pathlib import Path

# default do caminho MONTADO no container (bind-mount do credentials.json do host) — ver compose.
DEFAULT_CREDENTIALS_PATH = "/run/claude-credentials.json"


def read_oauth_token(path: str | None = None) -> str:
    """O `accessToken` OAuth atual do credentials.json (ou ""). Fail-safe: ausente/ilegível/sem
    o campo → "" (o chamador não atualiza). JSON: ``{"claudeAiOauth":{"accessToken":...}}``."""
    p = Path(path or DEFAULT_CREDENTIALS_PATH)
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return ""
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    tok = oauth.get("accessToken") if isinstance(oauth, dict) else None
    return str(tok) if isinstance(tok, str) and tok.startswith("sk-ant-") else ""
