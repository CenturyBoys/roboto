"""Login de assinatura Claude pela UI (multi-provedor, trilha O): roda `claude setup-token` num PTY,
captura o LINK de autorização e recebe o CÓDIGO de volta — sem terminal.

A Anthropic NÃO usa callback em localhost: o `redirect_uri` é a página dela
(`platform.claude.com/oauth/code/callback`), que EXIBE o código pro usuário copiar. Logo o fluxo é
sempre: abrir o link → autorizar → copiar o código → colar. Este módulo faz a ponte: `start()` sobe
o processo e devolve o link; `submit()` injeta o código no stdin do processo e colhe o token.

Precisa do binário `claude` na imagem (extra do motor). Não roda no CI (precisa do CLI + conta);
o parse de link/token é puro e testado; o start é validável ao vivo (sem completar o login).
"""

from __future__ import annotations

import asyncio
import os
import re
import select
import shutil
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# link que o setup-token imprime (claude.com/.../oauth/authorize?...) — capturado no PoC real.
AUTH_URL_RE = re.compile(r"https://claude\.com/\S*oauth/authorize\S*")
# token OAuth da assinatura (sk-ant-oat…); tolerante ao formato exato.
TOKEN_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def _clean(raw: bytes) -> str:
    return _ANSI_RE.sub("", raw.decode(errors="replace"))


def find_auth_url(text: str) -> str:
    m = AUTH_URL_RE.search(text)
    return m.group(0) if m else ""


def find_token(text: str) -> str:
    m = TOKEN_RE.search(text)
    return m.group(0) if m else ""


def _read_until(master: int, matcher: re.Pattern[str], timeout: float) -> tuple[str, bool]:
    """Lê do PTY (bloqueante, via to_thread) acumulando até casar o matcher ou dar timeout."""
    buf = b""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        ready, _, _ = select.select([master], [], [], 0.3)
        if master in ready:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            if matcher.search(_clean(buf)):
                return _clean(buf), True
    return _clean(buf), False


@dataclass
class _Session:
    proc: asyncio.subprocess.Process
    master: int
    created: float


class ClaudeLogin:
    """Gerencia sessões de login (start→submit) do `claude setup-token`. 1 por processo.
    As sessões ficam paradas no prompt 'Paste code here' entre as duas chamadas."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._sessions: dict[str, _Session] = {}
        self._seq = 0
        self._now = now  # injetável em teste

    @staticmethod
    def available() -> bool:
        return shutil.which("claude") is not None

    def _gc(self) -> None:
        """Mata sessões abandonadas (> 5 min) — o processo fica parado esperando o código."""
        dead = [k for k, s in self._sessions.items() if self._now() - s.created > 300]
        for k in dead:
            self._kill(k)

    def _kill(self, login_id: str) -> None:
        sess = self._sessions.pop(login_id, None)
        if sess is None:
            return
        try:
            sess.proc.send_signal(signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.close(sess.master)
        except OSError:
            pass

    async def start(self) -> Result[dict[str, str], Error]:
        """Sobe o `claude setup-token` e devolve {login_id, url}. O processo espera o código."""
        if not self.available():
            return Err(Error("engine", "binário `claude` ausente (imagem sem o motor)"))
        self._gc()
        master, slave = os.openpty()
        try:
            proc = await asyncio.create_subprocess_exec(
                "claude", "setup-token",
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            )
        except OSError as exc:
            os.close(master)
            os.close(slave)
            return Err(Error("engine", f"não deu p/ iniciar o login: {exc}"))
        os.close(slave)  # o filho tem a cópia dele
        text, ok = await asyncio.to_thread(_read_until, master, AUTH_URL_RE, 25.0)
        url = find_auth_url(text)
        if not ok or not url:
            try:
                proc.send_signal(signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(master)
            return Err(Error("engine", "não achei o link de autorização na saída do setup-token"))
        self._seq += 1
        login_id = f"login-{self._seq}"
        self._sessions[login_id] = _Session(proc=proc, master=master, created=self._now())
        return Ok({"login_id": login_id, "url": url})

    async def submit(self, login_id: str, code: str) -> Result[str, Error]:
        """Entrega o código ao processo parado e colhe o token. Fecha a sessão no fim."""
        sess = self._sessions.get(login_id)
        if sess is None:
            return Err(Error("engine", "sessão de login inexistente ou expirada"))
        try:
            os.write(sess.master, code.strip().encode() + b"\n")
        except OSError as exc:
            self._kill(login_id)
            return Err(Error("engine", f"falha ao enviar o código: {exc}"))
        text, ok = await asyncio.to_thread(_read_until, sess.master, TOKEN_RE, 30.0)
        token = find_token(text)
        self._kill(login_id)
        if not ok or not token:
            return Err(Error("engine", "código inválido ou token não retornado (tente de novo)"))
        return Ok(token)
