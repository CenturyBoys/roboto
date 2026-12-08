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
import fcntl
import os
import re
import select
import shutil
import signal
import struct
import termios
import time
from collections.abc import Callable
from dataclasses import dataclass

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# link que o setup-token imprime (claude.com|claude.ai/.../oauth/authorize?...) — do PoC real.
# charset de URL SEM bytes de controle (C0+DEL): ESC/BEL NÃO são \s, então um `\S*` ingênuo engolia
# o wrapper de hyperlink (OSC 8) e a URL duplicada. [^\s\x00-\x1f\x7f] corta no 1º control byte.
AUTH_URL_RE = re.compile(r"https://claude\.(?:com|ai)/[^\s\x00-\x1f\x7f]*oauth/authorize[^\s\x00-\x1f\x7f]*")
# token OAuth da assinatura (sk-ant-oat…); tolerante ao formato exato.
TOKEN_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")
# prompt que aparece DEPOIS da URL inteira ("Paste code here if prompted >") — sinal de que já deu
# p/ extrair a URL completa (evita a corrida de ler só o 1º pedaço).
PROMPT_RE = re.compile(r"(?i)paste\s*code")
# resultado da troca: token (sucesso) OU indício de erro/retry. Ler até aqui evita pendurar 45s
# esperando o processo FECHAR (ele fica vivo em "Press Enter to retry" quando o código expira).
RESULT_RE = re.compile(
    r"(?i)sk-ant-[A-Za-z0-9_-]{16,}|oauth error|invalid|expired|denied|press\s*enter"
)
# marcador de ERRO/retry (sem o token): para cedo no fracasso SEM pendurar; no sucesso lê até EOF.
ERROR_RE = re.compile(r"(?i)oauth error|invalid|expired|denied|press\s*enter")
# CSI (\x1b[...letra) + charset (\x1b(B) + save/restore cursor (\x1b7/\x1b8) + \x1b=/\x1b>.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b[()][AB0-2]|\x1b[=>78]")
# OSC (\x1b]…terminado por BEL ou ST). O Claude CLI embrulha o link num hyperlink OSC 8
# (\x1b]8;;URL\x07 texto \x1b]8;;\x07): sem remover isto, o BEL e a URL duplicada vazavam p/ dentro
# do link (viravam %07…%1B]8;; na UI). Remove abre+fecha, sobra só o texto visível (a URL limpa).
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _clean(raw: bytes) -> str:
    return _OSC_RE.sub("", _ANSI_RE.sub("", raw.decode(errors="replace")))


def _dewrap(text: str) -> str:
    """Desfaz a quebra que o PTY insere no meio da URL (wrap na largura do terminal): junta linhas
    coladas (``\\n`` + não-espaço). Linha em branco vira fronteira real — a URL fica contígua sem
    engolir o texto seguinte."""
    return re.sub(r"\n(?=\S)", "", text.replace("\r", ""))


def find_auth_url(text: str) -> str:
    m = AUTH_URL_RE.search(_dewrap(text))  # desfaz o wrap do PTY antes de casar (senão trunca)
    return m.group(0) if m else ""


def find_token(text: str) -> str:
    # o setup-token cospe DOIS sk-ant-… na saída: um access token CURTO (sk-ant-at…) que NÃO
    # autentica o motor (CLI responde "Not logged in") e o token DURÁVEL (sk-ant-oat…). Como o
    # access vinha ANTES, o .search() pegava ele — bug que entregava o token errado pela UI.
    # PREFERE o durável (oat); só cai no genérico se não houver oat.
    matches = TOKEN_RE.findall(text)  # PTY largo → token numa linha; sem dewrap (não cola o resto)
    for tok in matches:
        if tok.startswith("sk-ant-oat"):
            return str(tok)
    if matches:
        return str(matches[0])
    # fallback tolerante: linha que pareça credencial longa (sem espaço, base64/url-safe). URLs
    # (têm ://,?,&,%) e máscaras (*) não casam o charset → não entram por engano.
    for line in reversed(text.splitlines()):
        token = line.strip()
        if len(token) >= 40 and re.fullmatch(r"[A-Za-z0-9_\-.=+/]+", token):
            return token
    return ""


def diagnose_output(text: str) -> str:
    """Resumo NÃO-secreto da saída (p/ achar o formato do token quando o parser falha): flags de
    palavra-chave + últimas linhas como 'prefixo…(tamanho)'. Só o começo de cada linha."""
    low = text.lower()
    _words = ("error", "invalid", "expired", "denied", "fail", "sk-ant", "token")
    flags = [w for w in _words if w in low]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    tail = " | ".join(f"{ln[:10]}…({len(ln)})" for ln in lines[-5:]) or "(saída vazia)"
    return f"flags={flags} tail=[{tail}]"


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
            if matcher.search(_dewrap(_clean(buf))):  # dewrap: casa mesmo com o wrap do PTY
                return _clean(buf), True
    return _clean(buf), False


def _drain(master: int, timeout: float) -> str:
    """Lê do PTY até o processo FECHAR (EOF) ou dar timeout — p/ colher a saída final completa (o
    setup-token imprime o token e sai), sem parar num token parcial."""
    buf = b""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        ready, _, _ = select.select([master], [], [], 0.3)
        if master in ready:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:  # EOF: o processo terminou
                break
            buf += chunk
    return _clean(buf)


def _read_result(master: int, timeout: float) -> str:
    """Colhe o RESULTADO da troca: lê até o processo FECHAR (EOF = sucesso → token COMPLETO e já
    renderizado) OU até um marcador de ERRO/retry (fracasso → não pendura). Melhor que parar no 1º
    match do token, que podia pegar um pedaço ainda sendo desenhado pelo TUI."""
    buf = b""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        ready, _, _ = select.select([master], [], [], 0.3)
        if master in ready:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:  # EOF: sucesso, saída completa
                break
            buf += chunk
            if ERROR_RE.search(_clean(buf)):  # erro/retry: para já (não espera o timeout)
                break
    return _clean(buf)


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
        # PTY LARGO (4000 colunas): o setup-token imprime a URL numa linha só, sem o wrap que
        # truncava o link (faltava redirect_uri). Belt-and-suspenders com o _dewrap.
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 4000, 0, 0))
        except OSError:
            pass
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
        # espera o PROMPT (vem DEPOIS da URL inteira) → garante o link completo no buffer.
        text, _ = await asyncio.to_thread(_read_until, master, PROMPT_RE, 25.0)
        url = find_auth_url(text)
        if not url:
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
            # Primeiro a COLAGEM do código, depois (com um respiro) o ENTER separado. O TUI (Ink)
            # trata um burst grande como paste e ENGOLE um "\r" grudado no fim → a troca não roda.
            # "\r" = Enter no modo raw (não "\n"). Separar resolve códigos longos (#1 causa do bug).
            os.write(sess.master, code.strip().encode())
            await asyncio.sleep(0.4)
            os.write(sess.master, b"\r")
        except OSError as exc:
            self._kill(login_id)
            return Err(Error("engine", f"falha ao enviar o código: {exc}"))
        # lê até o processo FECHAR (sucesso → token completo) ou erro/retry (não pendura).
        text = await asyncio.to_thread(_read_result, sess.master, 30.0)
        token = find_token(text)
        # diagnóstico (operador): token OAuth válido começa com `sk-ant-oat`. Se vier diferente, a
        # captura corrompeu — loga os ~24 primeiros chars das linhas `sk-ant` (repr, mostra escapes
        # escondidos) p/ achar o byte perdido SEM despejar o token inteiro.
        if token and not token.startswith("sk-ant-oat"):
            amostra = [repr(ln.strip()[:24]) for ln in text.splitlines() if "sk-ant" in ln][:2]
            print(f"[oauth] token com prefixo inesperado — região: {amostra}", flush=True)
        self._kill(login_id)
        if not token:
            # diagnóstico não-secreto p/ achar o formato do token / ver se foi erro de código.
            diag = diagnose_output(text)
            print(f"[oauth] setup-token sem token — {diag}", flush=True)  # log do operador
            hint = " (o código provavelmente expirou — refaça rápido)" if "error" in diag else ""
            return Err(Error("engine", f"token não retornado{hint}. Saída do CLI: {diag}"))
        return Ok(token)
