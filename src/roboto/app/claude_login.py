"""Login de assinatura Claude pela UI (multi-provedor, trilha O): fluxo OAuth 2.0 PKCE DIRETO
contra a Anthropic — SEM o binário `claude`, SEM screen-scraping de PTY.

A Anthropic NÃO usa callback em localhost: o `redirect_uri` é a página dela
(`console.anthropic.com/oauth/code/callback`), que EXIBE o código pro usuário copiar. Logo o fluxo é
sempre: abrir o link de autorização → autorizar → copiar o código → colar. Este módulo faz a ponte:
`start()` gera o PKCE (`code_verifier`+`code_challenge`) + `state`, monta a URL de autorização e
guarda a sessão em memória; `submit()` troca o código colado pelo token durável (`sk-ant-oat…`) no
endpoint de token (grant `authorization_code`).

Por que trocou o PTY: o `claude setup-token` passou (CLI 2.1.335) a truncar a URL e MASCARAR o token
na tela → o parser quebrava. O fluxo direto não depende de ler a tela do CLI e funciona inclusive na
imagem cockpit-only (sem o motor).

O núcleo é PURO e testável sem rede: `make_pkce`/`build_authorize_url`/`parse_code`/
`build_token_payload`/`parse_token_response`. O único I/O (POST da troca) é INJETADO (padrão
`PostJson` do [[token_sync]]); o default usa httpx.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from roboto.app.token_sync import CLI_USER_AGENT, OAUTH_CLIENT_ID, OAUTH_TOKEN_URL
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# constantes PÚBLICAS do fluxo OAuth do Claude Code (confirmadas na doc do fluxo — ver docstring do
# módulo e subscription-seat.md). Reusa client_id/token_url do token_sync (mesma linhagem OAuth).
OAUTH_AUTHORIZE_URL = "https://claude.com/cai/oauth/authorize"
OAUTH_REDIRECT_URI = "https://platform.claude.com/oauth/code/callback"
OAUTH_SCOPE = "org:create_api_key user:profile user:inference"

# sessões abandonadas morrem em 10 min (o código de autorização da Anthropic expira rápido).
SESSION_TTL_S = 600.0

# POST JSON injetável: (url, payload) -> (status, corpo). O daemon passa um que usa httpx; o teste,
# um fake. Mantém este módulo sem dependência de rede (puro + injeção). Mesmo shape do token_sync.
PostJson = Callable[[str, dict[str, object]], Awaitable[tuple[int, dict[str, object]]]]


def make_pkce(gen_verifier: Callable[[], str] | None = None) -> tuple[str, str]:
    """Gera o par PKCE (code_verifier, code_challenge). O verifier é urlsafe de 43–128 chars; o
    challenge = base64url(sha256(verifier)) SEM padding `=`. `gen_verifier` é injetável p/ testes
    determinísticos. Puro."""
    verifier = gen_verifier() if gen_verifier is not None else secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    challenge: str,
    state: str,
    authorize_url: str = OAUTH_AUTHORIZE_URL,
) -> str:
    """Monta a URL de autorização OAuth (PKCE). `code=true` pede a página amigável que EXIBE o
    código p/ copiar (não há callback em localhost). Puro — testável sem rede."""
    params = {
        "code": "true",
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scope,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return f"{authorize_url}?{urlencode(params)}"


def parse_code(pasted: str) -> tuple[str, str | None]:
    """Normaliza o valor colado. A página de callback costuma mostrar `CODE#STATE` (código e state
    unidos por `#`): devolve (code, state) — o state é a parte DEPOIS do `#` (ou None se ausente).
    Apara espaços. Puro."""
    cleaned = pasted.strip()
    if "#" in cleaned:
        code, _, state = cleaned.partition("#")
        return code.strip(), (state.strip() or None)
    return cleaned, None


def build_token_payload(
    code: str,
    verifier: str,
    *,
    client_id: str,
    redirect_uri: str,
    state: str | None = None,
) -> dict[str, object]:
    """Corpo do POST da troca `authorization_code` → token. Inclui `state` quando presente (o fluxo
    do Claude Code manda o state de volta junto). Puro — testável sem rede."""
    payload: dict[str, object] = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    if state:
        payload["state"] = state
    return payload


def parse_token_response(data: dict[str, object]) -> str | None:
    """Extrai o `access_token` durável (`sk-ant-…`) da resposta JSON da troca. None se ausente ou
    fora do formato esperado. Puro."""
    at = data.get("access_token")
    if isinstance(at, str) and at.startswith("sk-ant-"):
        return at
    return None


@dataclass(frozen=True)
class TokenExchange:
    """Resultado COMPLETO da troca OAuth: o access EFÊMERO + o que permite renovar sozinho (#455).

    Antes só o ``access`` sobrevivia à troca — o ``refresh``/``expires`` eram descartados, então o
    auto-refresh não tinha com o que renovar e o access vencia (~8h) → 401. Guardar os três fecha o
    laço: ``expires_at_ms`` é o vencimento ABSOLUTO (epoch ms), já calculado do ``expires_in``."""

    access: str
    refresh: str = ""
    expires_at_ms: int = 0


def parse_token_full(data: dict[str, object], now_ms: int) -> TokenExchange | None:
    """Extrai access + refresh_token + expires da resposta da troca. ``expires_in`` (segundos) vira
    ``expires_at_ms`` ABSOLUTO (``now_ms`` injetável p/ teste determinístico), no mesmo formato que
    o token_sync espera (ver ``parse_refresh_response``). None sem access. Puro — não loga."""
    at = parse_token_response(data)
    if at is None:
        return None
    rt = data.get("refresh_token")
    exp_in = data.get("expires_in")
    exp_ms = now_ms + int(exp_in) * 1000 if isinstance(exp_in, (int, float)) else 0
    return TokenExchange(
        access=at,
        refresh=rt if isinstance(rt, str) else "",
        expires_at_ms=exp_ms,
    )


def _error_hint(data: dict[str, object]) -> str:
    """Resumo NÃO-secreto do erro da resposta (campos `error`/`error_description`), p/ a mensagem ao
    operador. Nunca inclui token/segredo."""
    parts = [
        str(data[k]) for k in ("error", "error_description") if isinstance(data.get(k), str)
    ]
    return f" ({'; '.join(parts)})" if parts else ""


async def _httpx_post(
    url: str, payload: dict[str, object]
) -> tuple[int, dict[str, object]]:
    """POST JSON default (httpx). Isolado p/ ser substituível por um fake em teste (sem rede)."""
    import httpx

    async with httpx.AsyncClient(timeout=30.0) as c:
        r = await c.post(url, json=payload, headers={"User-Agent": CLI_USER_AGENT})
        try:
            body = r.json()
        except ValueError:
            body = {}
        return r.status_code, body if isinstance(body, dict) else {}


@dataclass
class _Session:
    verifier: str
    state: str
    created: float


class ClaudeLogin:
    """Gerencia sessões de login OAuth (start→submit) da assinatura Claude. SEM subprocess, SEM o
    binário `claude`. As sessões guardam o PKCE/state entre as duas chamadas (em memória)."""

    def __init__(
        self,
        *,
        now: Callable[[], float] = time.monotonic,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        post: PostJson | None = None,
        gen_verifier: Callable[[], str] | None = None,
        gen_state: Callable[[], str] | None = None,
        client_id: str = OAUTH_CLIENT_ID,
        redirect_uri: str = OAUTH_REDIRECT_URI,
        scope: str = OAUTH_SCOPE,
        token_url: str = OAUTH_TOKEN_URL,
        authorize_url: str = OAUTH_AUTHORIZE_URL,
    ) -> None:
        self._sessions: dict[str, _Session] = {}
        self._seq = 0
        self._now = now  # relógio monotônico (TTL de sessão) — injetável em teste
        self._now_ms = now_ms  # relógio epoch-ms (p/ calcular expires_at_ms) — injetável em teste
        self._post = post or _httpx_post  # I/O injetável (default httpx)
        self._gen_verifier = gen_verifier  # PKCE determinístico em teste
        self._gen_state = gen_state or (lambda: secrets.token_urlsafe(24))
        self._client_id = client_id
        self._redirect_uri = redirect_uri
        self._scope = scope
        self._token_url = token_url
        self._authorize_url = authorize_url

    @staticmethod
    def available() -> bool:
        # OAuth direto não depende do binário `claude` — o fluxo funciona na imagem cockpit-only.
        return True

    def _gc(self) -> None:
        """Descarta sessões abandonadas (> TTL): o código de autorização expira rápido."""
        dead = [k for k, s in self._sessions.items() if self._now() - s.created > SESSION_TTL_S]
        for k in dead:
            self._sessions.pop(k, None)

    async def start(self) -> Result[dict[str, str], Error]:
        """Gera PKCE+state, monta a URL de autorização e guarda a sessão. Devolve {login_id, url}.
        Não faz I/O — não pode falhar por rede (ao contrário do antigo setup-token)."""
        self._gc()
        verifier, challenge = make_pkce(self._gen_verifier)
        state = self._gen_state()
        url = build_authorize_url(
            client_id=self._client_id,
            redirect_uri=self._redirect_uri,
            scope=self._scope,
            challenge=challenge,
            state=state,
            authorize_url=self._authorize_url,
        )
        self._seq += 1
        login_id = f"login-{self._seq}"
        self._sessions[login_id] = _Session(verifier=verifier, state=state, created=self._now())
        return Ok({"login_id": login_id, "url": url})

    async def submit(self, login_id: str, code: str) -> Result[TokenExchange, Error]:
        """Troca o código colado pelo token. Devolve o TRIO (access + refresh + expires) p/ o
        auto-refresh (#455), não só o access. Trata `CODE#STATE`. Fecha a sessão no fim."""
        self._gc()
        sess = self._sessions.get(login_id)
        if sess is None:
            return Err(Error("engine", "sessão de login inexistente ou expirada"))
        parsed_code, pasted_state = parse_code(code)
        if not parsed_code:
            return Err(Error("engine", "código vazio — cole o código mostrado após autorizar"))
        # o state colado (parte após `#`) deve bater com o guardado — garante que o código casa com
        # esta sessão. Se o usuário colou só o código (sem `#state`), confia no state guardado.
        state = pasted_state or sess.state
        payload = build_token_payload(
            parsed_code,
            sess.verifier,
            client_id=self._client_id,
            redirect_uri=self._redirect_uri,
            state=state,
        )
        try:
            status, data = await self._post(self._token_url, payload)
        except Exception as exc:  # noqa: BLE001 — qualquer erro de rede vira valor (Err), não raise
            self._sessions.pop(login_id, None)
            return Err(Error("engine", f"falha ao trocar o código pelo token: {exc}"))
        if status == 429:
            # Rate-limit da Anthropic (429) na troca code/token. Não é erro do código: o código não
            # foi consumido (recusado antes de processar) — mantemos a sessão viva p/ reenviar sem
            # gerar outro link. Cada tentativa renova a janela: por isso o cooldown importa.
            return Err(Error(
                "rate_limit",
                "A Anthropic limitou as tentativas de login (HTTP 429 — rate limit); "
                "não é erro do seu código. Aguarde ~30–60 min SEM tentar (cada tentativa "
                "renova a espera); depois gere o link de novo, faça o login e cole o código. "
                "Se precisar agora, cole um token existente (sk-ant-oat…) no card da conta.",
            ))
        self._sessions.pop(login_id, None)  # sessão é de uso único (sucesso ou falha definitiva)
        token = parse_token_full(data, self._now_ms())
        if status != 200 or token is None:
            hint = _error_hint(data)
            if status != 200 and not hint:
                hint = f" (HTTP {status})"
            return Err(Error("engine", f"token não retornado{hint} — o código pode ter expirado"))
        return Ok(token)
