"""Auto-refresh do token de assinatura (trilha O).

Dois modos, do mais simples ao mais robusto:
- **host-dependente** (original): o CLI do host mantém o `~/.claude/.credentials.json` fresco
  (renova via refreshToken antes de vencer); montamos read-only e lemos o `accessToken`.
- **host-INdependente** (este módulo, #2): se o host estiver dormindo/desligado, o token vence e a
  frota morre de madrugada. Então o CONTAINER renova ele mesmo usando o `refreshToken` contra o
  endpoint OAuth do Claude Code — e persiste o resultado num CACHE gravável (o refreshToken
  ROTACIONA a cada refresh; sem persistir, o próximo refresh usaria um token velho e falharia).

Aqui vive o núcleo PURO (parse/decisão/montar-requisição/parsear-resposta), testável sem rede nem
daemon; o I/O (POST httpx, escrever o cache) é injetado pelo chamador. Ver [[token_sync]].
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

# default do caminho MONTADO no container (bind-mount do credentials.json do host) — ver compose.
DEFAULT_CREDENTIALS_PATH = "/run/claude-credentials.json"

# Endpoint/credencial OAuth do Claude Code (constantes PÚBLICAS do fluxo do CLI). Configuráveis por
# env (ROBOTO_OAUTH_*) p/ corrigir sem rebuild se a Anthropic mudar — o refresh é best-effort.
# ATENÇÃO (rebrand Anthropic→Claude): os endpoints migraram de console.anthropic.com/claude.ai para
# platform.claude.com/claude.com. O host ANTIGO responde 404 (e 429 p/ UA não-CLI) — fazia o login
# dar "rate limit" e o refresh falhar → o token virava "OAuth token revoked". (#455)
OAUTH_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
OAUTH_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
# User-Agent de CLI legítimo: o endpoint OAuth ESTRANGULA (429) requisição sem UA claude-cli — o UA
# genérico tomava 429 em qualquer rede, enquanto o CLI real logava. Alinhado ao claude-cli.
CLI_USER_AGENT = "claude-cli/2.1.316 (external, cli)"

# margem p/ renovar ANTES de vencer (20 min): não espera expirar — renova com folga no tick de 90s.
REFRESH_MARGIN_MS = 20 * 60 * 1000

# POST JSON injetável: (url, payload) -> (status, corpo). O daemon passa um que usa httpx; o teste,
# um fake. Mantém este módulo sem dependência de rede (puro + injeção).
PostJson = Callable[[str, dict[str, object]], Awaitable[tuple[int, dict[str, object]]]]


@dataclass(frozen=True)
class Credentials:
    """Credencial OAuth da assinatura: o token efetivo + o que precisa p/ renovar sozinho."""

    access_token: str
    refresh_token: str = ""
    expires_at_ms: int = 0  # epoch ms; 0 = desconhecido (trata como "pode vencer" → tenta refresh)


def _parse_oauth(data: object) -> Credentials | None:
    """Extrai Credentials do JSON do credentials.json (``{"claudeAiOauth":{...}}`` ou plano)."""
    if not isinstance(data, dict):
        return None
    o = data.get("claudeAiOauth")
    o = o if isinstance(o, dict) else data
    tok = o.get("accessToken")
    if not (isinstance(tok, str) and tok.startswith("sk-ant-")):
        return None
    rt = o.get("refreshToken")
    exp = o.get("expiresAt")
    return Credentials(
        access_token=tok,
        refresh_token=rt if isinstance(rt, str) else "",
        expires_at_ms=int(exp) if isinstance(exp, (int, float)) else 0,
    )


def read_credentials(path: str | None = None) -> Credentials | None:
    """Lê as Credentials de um credentials.json. Fail-safe: ausente/ilegível → None (não quebra)."""
    p = Path(path or DEFAULT_CREDENTIALS_PATH)
    try:
        return _parse_oauth(json.loads(p.read_text()))
    except (OSError, ValueError):
        return None


def read_oauth_token(path: str | None = None) -> str:
    """O `accessToken` OAuth atual (ou ""). Back-compat: o chamador antigo só quer a string."""
    creds = read_credentials(path)
    return creds.access_token if creds else ""


def write_credentials(path: str, creds: Credentials) -> bool:
    """Grava Credentials no credentials.json, PRESERVANDO os campos que já estavam no arquivo (ex.:
    ``scopes``/``subscriptionType`` que o CLI escreve) — só atualiza os 3 campos OAuth. Assim o
    arquivo do SEAT DEDICADO do bot (seat A, linhagem própria) segue válido p/ o CLI mesmo depois do
    container regravá-lo a cada refresh. Best-effort: erro de I/O → False (o chamador segue). Cria o
    diretório se preciso."""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, object] = {}
        try:
            loaded = json.loads(p.read_text())
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}  # ausente/ilegível → começa limpo (sem extras a preservar)
        oauth_raw = existing.get("claudeAiOauth")
        oauth: dict[str, object] = dict(oauth_raw) if isinstance(oauth_raw, dict) else {}
        oauth["accessToken"] = creds.access_token
        oauth["refreshToken"] = creds.refresh_token
        oauth["expiresAt"] = creds.expires_at_ms
        existing["claudeAiOauth"] = oauth
        p.write_text(json.dumps(existing))
        return True
    except OSError:
        return False


def fresher(a: Credentials | None, b: Credentials | None) -> Credentials | None:
    """A credencial com o MAIOR expiresAt (a mais nova). Usado p/ escolher entre host e cache: o que
    tiver o token que vence mais tarde é o mais recente. None se ambos None."""
    if a is None:
        return b
    if b is None:
        return a
    return a if a.expires_at_ms >= b.expires_at_ms else b


def needs_refresh(creds: Credentials, now_ms: int, margin_ms: int = REFRESH_MARGIN_MS) -> bool:
    """Está dentro da margem de vencimento (ou já venceu)? → renovar. expires_at_ms=0 (desconhecido)
    também pede refresh (não dá p/ confiar que está válido)."""
    return creds.expires_at_ms <= now_ms + margin_ms


def build_refresh_payload(refresh_token: str, client_id: str) -> dict[str, object]:
    """Corpo do POST de refresh (grant_type=refresh_token). Puro — testável sem rede."""
    return {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }


def parse_refresh_response(
    data: dict[str, object], now_ms: int, *, prev_refresh: str = ""
) -> Credentials | None:
    """Interpreta a resposta do endpoint OAuth. `expires_in` (segundos) vira expires_at_ms absoluto.
    Mantém o refreshToken anterior se a resposta não trouxer novo. None sem access_token válido."""
    at = data.get("access_token")
    if not (isinstance(at, str) and at.startswith("sk-ant-")):
        return None
    rt = data.get("refresh_token")
    exp_in = data.get("expires_in")
    exp_ms = now_ms + int(exp_in) * 1000 if isinstance(exp_in, (int, float)) else 0
    return Credentials(
        access_token=at,
        refresh_token=rt if isinstance(rt, str) and rt else prev_refresh,
        expires_at_ms=exp_ms,
    )


async def refresh_oauth(
    refresh_token: str, now_ms: int, *, post: PostJson,
    token_url: str = OAUTH_TOKEN_URL, client_id: str = OAUTH_CLIENT_ID,
) -> Credentials | None:
    """Renova o token via `refresh_token` contra o endpoint OAuth. Best-effort: sem refresh_token,
    status != 200 ou corpo inválido → None (o chamador cai no fallback). I/O (POST) é injetado."""
    if not refresh_token:
        return None
    try:
        status, data = await post(token_url, build_refresh_payload(refresh_token, client_id))
    except Exception:  # noqa: BLE001 — refresh é best-effort; qualquer erro de rede → None
        return None
    if status != 200:
        return None
    return parse_refresh_response(data, now_ms, prev_refresh=refresh_token)


async def sync_subscription_token(
    *,
    seed_token: str,
    save_token: Callable[[str], Awaitable[object]],
    post: PostJson,
    now_ms: int,
    host_path: str,
    cache_path: str,
    seed_refresh: str = "",
    seed_expires_at_ms: int = 0,
    save_credentials: Callable[[Credentials], Awaitable[object]] | None = None,
    margin_ms: int = REFRESH_MARGIN_MS,
    token_url: str = OAUTH_TOKEN_URL,
    client_id: str = OAUTH_CLIENT_ID,
    on_refresh: Callable[[], None] | None = None,
) -> Credentials | None:
    """Um ciclo de sync do token de assinatura: escolhe o mais FRESCO (host vs cache), renova pelo
    `refreshToken` se dentro da `margin_ms` de vencimento (persistindo no cache, que ROTACIONA), e
    HOT-RELOAD da conta se o token mudou. I/O todo injetado → puro-testável.

    Fecha o laço do #455: o container do cockpit NÃO tem o credentials.json do host — a semente vem
    da CONTA (`seed_*`). Antes a semente era só o access (sem refresh) → `cur.refresh_token` vazio →
    NUNCA renovava → o access vencia (~8h) → 401. Agora `seed_refresh`/`seed_expires_at_ms` dão a
    base de refresh, e quando renova chamamos `save_credentials` com o TRIO novo (access rotacionado
    + refresh rotacionado + novo expires) p/ gravar de volta na conta — o motor lê o access por-run.
    Sem refresh_token (conta antiga, pré-#455) degrada p/ o comportamento de hoje (não renova, não
    quebra). `save_token` (back-comp) recebe só o access p/ quem ainda quer a string.

    `margin_ms` é o botão de agressividade: o TICK periódico usa a margem padrão (20min); o chamador
    PRÉ-SPAWN passa uma margem do tamanho de um run INTEIRO — assim o run nasce com TTL cheio e não
    estoura o token no meio (401 mid-run), já que o motor lê o token só 1x no spawn. Ver token_sync.
    """
    cur = fresher(read_credentials(host_path), read_credentials(cache_path))
    if cur is None and seed_token:  # sem arquivo (cockpit): a CONTA é a base de refresh
        cur = Credentials(
            access_token=seed_token, refresh_token=seed_refresh, expires_at_ms=seed_expires_at_ms
        )
    refreshed = False
    if cur is not None and needs_refresh(cur, now_ms, margin_ms) and cur.refresh_token:
        novo = await refresh_oauth(
            cur.refresh_token, now_ms, post=post, token_url=token_url, client_id=client_id
        )
        if novo is not None:
            write_credentials(cache_path, novo)  # persiste (refreshToken rotaciona!)
            cur = novo
            refreshed = True
            if on_refresh is not None:
                on_refresh()
    if cur is not None and cur.access_token and cur.access_token != seed_token:
        # hot-reload: lido POR-RUN, não toca run em curso. Grava o TRIO novo (refresh+expires) na
        # conta quando renovou — senão o próximo boot volta a semear sem refresh e o laço reabre.
        if refreshed and save_credentials is not None:
            await save_credentials(cur)
        else:
            await save_token(cur.access_token)
    return cur
