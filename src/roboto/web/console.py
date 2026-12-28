"""Console web operacional (D25) — mesma store do Telegram (sem estado próprio).

Rotas de leitura + ações autorizadas sobre as execuções. Auth por **bearer token** e **isolamento
por empresa** (tenant do processo, D17): um run de outra empresa responde 404. `console_routes`
devolve a lista de rotas para compor com o webhook no mesmo app ASGI (ver `web/app.py`).
O terminal tmux (ttyd/Wetty) é infra à parte; aqui só devolvemos a URL configurada.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles

from roboto.agents.breakdown import (
    Breakdown,
    SubIssueSkeleton,
    breakdown_verdict,
    is_decomposable,
    is_epic,
    review_breakdown,
    run_breakdown_pipeline,
    strip_ceremony,
)
from roboto.agents.refiner import IssueDraft, breakdown_converse, converse
from roboto.agents.review import (
    PullRequest,
    check_issue_readiness,
    check_issue_size,
    montar_review,
    revisar_pr,
)
from roboto.app.breakdown_apply import materialize_breakdown
from roboto.app.budget import assess as assess_budget
from roboto.app.claude_login import ClaudeLogin
from roboto.app.comment_poll import BOT_MARKER
from roboto.app.deps import blocking_labels
from roboto.app.env_metrics import collect as collect_env_metrics
from roboto.app.epic_driver import drive_epic, plan_epic
from roboto.app.issue_tree_cache import compute_tree_payload, tree_cache
from roboto.app.jev_guard import assess as assess_risk
from roboto.app.jev_guard import files_from_diff
from roboto.app.live_accounts import LiveAccounts
from roboto.app.live_models import LiveModels
from roboto.app.live_secret_allowlist import LiveSecretAllowlist
from roboto.app.loops import ISSUE_BODY_END, ISSUE_BODY_START
from roboto.app.model_catalog import HttpGetter, fetch_models
from roboto.app.policy import Autonomy
from roboto.app.secret_scan import paths_from_block_text
from roboto.app.session_hub import SessionHub
from roboto.app.task_class import TaskType, classificar_task, is_single_deliverable
from roboto.app.tmux_copilot import session_name
from roboto.app.tool_usage import ToolUsage, summarize
from roboto.app.vscode_control import start as vscode_start
from roboto.app.vscode_control import status as vscode_status
from roboto.app.vscode_control import stop as vscode_stop
from roboto.config import IssueProvidersConfig
from roboto.issues.forge_urls import pr_url
from roboto.issues.jira_provider import DEFAULT_STATUS_MAP as JIRA_DEFAULT_STATUS_MAP
from roboto.issues.monday_provider import DEFAULT_STATUS_MAP as MONDAY_DEFAULT_STATUS_MAP
from roboto.issues.port import Forge, IssueId, PrId, StatusCanonico, is_bot_issue
from roboto.issues.trello_provider import DEFAULT_STATUS_MAP as TRELLO_DEFAULT_STATUS_MAP
from roboto.llm.decide import Decider
from roboto.llm.port import ModelGateway
from roboto.orchestrator.model import (
    GithubEvent,
    Interaction,
    InteractionKind,
    LlmCall,
    Run,
    RunState,
    Session,
    SessionEvent,
)
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok
from roboto.web.viewer import VIEWER_HTML


def normalize_repo(origin: str) -> str:
    """Canoniza uma ORIGIN de repo em ``owner/repo`` (ou grupo aninhado do GitLab). HOST-AGNÓSTICO.

    Aceita (e normaliza para o caminho DEPOIS do host, sem ``.git`` nem barras sobrando):
      - ``https://github.com/owner/repo`` / ``…repo.git`` (qualquer host) → ``owner/repo``
      - ``git@github.com:owner/repo.git`` (forma SSH) → ``owner/repo``
      - ``owner/repo`` (já canônico; trim + tira ``.git``/barras) → ``owner/repo``
      - grupos aninhados do GitLab (``group/sub/project``) são válidos (2+ segmentos).
    Inválido (vazio, sem ``/``, menos de 2 segmentos) → ``ValueError`` nomeando a origin."""
    raw = (origin or "").strip()

    def _invalid() -> ValueError:
        return ValueError(f"origin inválido: {raw!r} — use owner/repo ou a URL do repo")

    if not raw:
        raise _invalid()
    path = raw
    # URL com esquema (https://host/..., ssh://host/...): fica com o que vem depois do host.
    if "://" in path:
        after_scheme = path.split("://", 1)[1]
        path = after_scheme.split("/", 1)[1] if "/" in after_scheme else ""
    elif path.startswith("git@") or (":" in path and "/" not in path.split(":", 1)[0]):
        # forma SSH scp-like: git@host:owner/repo(.git) → o caminho é o que vem depois do ":".
        path = path.split(":", 1)[1] if ":" in path else path
    # normaliza bordas: barras sobrando e sufixo .git.
    path = path.strip().strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    path = path.strip("/")
    segments = [s for s in path.split("/") if s]
    if len(segments) < 2:
        raise _invalid()
    return "/".join(segments)


def _extract_proposal(msgs: list[str]) -> str:
    """Corpo LIMPO da issue a partir das mensagens do motor (pré-preenche o "📝 Aplicar na issue").

    1) Preferência: o trecho ENTRE os marcadores `===ISSUE-INICIO===`/`===ISSUE-FIM===` da última
       mensagem que os tiver — é o corpo sem preâmbulo ("vou propor…") nem comentário. Ancora no
       MIOLO (`ISSUE-INICIO`/`ISSUE-FIM`) porque o modelo às vezes quebra os `===` numa linha à
       parte (markdown trata `===` como régua); a decoração `===` das bordas é removida.
    2) Fallback (runs antigos / refino via chat, sem marcadores): a última mensagem que PARECE uma
       issue refinada (seções/critérios); senão a mais longa. Evita pegar conversa curta ou erro.
    """
    start = ISSUE_BODY_START.strip("=")  # "ISSUE-INICIO" — miolo estável, imune à quebra dos `===`
    end = ISSUE_BODY_END.strip("=")
    for text in reversed(msgs):
        if start in text:
            inner = text.split(start, 1)[1].split(end, 1)[0]
            cleaned = inner.strip().strip("=").strip()
            if cleaned:
                return cleaned
    # descarta mensagens de ERRO (ex.: "selected model ... may not exist"): um refino que falhou não
    # pode virar "proposta" no textarea do aplicar — melhor devolver vazio do que o texto do erro.
    usable = [m for m in msgs if not _looks_like_error(m) and not _looks_like_status(m)]
    markers = ("Critérios de aceite", "## Contexto", "Definition of Done", "Escopo", "DoD")
    looks_like = [m for m in usable if any(k in m for k in markers)]
    if looks_like:
        return looks_like[-1]
    # catch-all (refino via chat SEM marcadores) só se for SUBSTANCIAL: uma issue refinada é longa;
    # status/placeholder ("motor iniciado…", "Proposta emitida sem marcadores") são curtos e NÃO
    # podem virar "Aplicar na issue" — um refino que falhou não tem proposta. #455
    longest = max(usable, key=len) if usable else ""
    return longest if len(longest) >= 200 else ""


def _looks_like_error(text: str) -> bool:
    low = text.lower()
    return any(
        s in low
        for s in (
            "may not exist or you may not have access",
            "selected model",
            "api error",
            "error from provider",
        )
    )


def _looks_like_status(text: str) -> bool:
    # STATUS/placeholder do harness (não é proposta de issue): não pode virar "Aplicar na issue".
    # Um refino que só emitiu status (motor não produziu corpo) NÃO tem o que aplicar. #455
    low = text.lower()
    return any(
        s in low
        for s in (
            "motor iniciado",
            "aguardando atividade",
            "proposta emitida",
            "sem marcadores",
        )
    )


# SPA buildado pelo front (web/ui → vite build). Se presente, o console serve o app React; senão,
# cai no viewer legado embutido (dev/teste sem Node não quebram). Ver research/O §7.
_STATIC_DIR = Path(__file__).parent / "static"
_SPA_INDEX = _STATIC_DIR / "index.html"
_SPA_ASSETS = _STATIC_DIR / "assets"

# favicon: raio ⚡ (amarelo Potter) em quadrado escuro arredondado
_FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='7' fill='#0f1115'/>"
    "<path d='M19 3 L8 18 h6 l-3 11 L24 13 h-7 z' fill='#ffd21e'/></svg>"
)

# PWA (Fatia 1, trilha O): manifest + service worker tornam o console instalável na máquina e
# acessível por VPN como app. O ícone reusa o favicon SVG (purpose any+maskable).
_MANIFEST_JSON = (
    '{"name":"Potter · console","short_name":"Potter",'
    '"description":"Cockpit do fleet roboto","start_url":"/","scope":"/",'
    '"display":"standalone","background_color":"#0f1115","theme_color":"#0f1115",'
    '"icons":[{"src":"/favicon.svg","sizes":"any","type":"image/svg+xml","purpose":"any"},'
    '{"src":"/favicon.svg","sizes":"any","type":"image/svg+xml","purpose":"maskable"}]}'
)

# O service worker cacheia SÓ o shell (navegação) p/ abrir offline; dados/API vão SEMPRE à rede —
# carregam o bearer e nunca podem ser cacheados. Ter um handler de fetch é o que torna instalável.
# AUTO-UPDATE (#): `SHELL` carrega o hash do BUILD (``__SHELL_VERSION__`` → hash do index.html). A
# cada deploy novo o conteúdo do sw.js MUDA → o browser detecta um SW novo → install re-cacheia o
# shell fresco → activate apaga o velho → clients.claim + o front recarrega (controllerchange). Sem
# isso o `v1` fixo nunca mudava e a aba ficava presa no shell em cache (bug do "carregando…").
_SERVICE_WORKER_JS = """\
const SHELL='potter-shell-__SHELL_VERSION__';
self.addEventListener('install',e=>{e.waitUntil(caches.open(SHELL).then(c=>c.add('/')));
 self.skipWaiting();});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(
 ks.filter(k=>k!==SHELL).map(k=>caches.delete(k)))).then(()=>self.clients.claim()));});
self.addEventListener('fetch',e=>{ if(e.request.mode==='navigate'){
 e.respondWith(fetch(e.request).catch(()=>caches.match('/'))); } });
"""


def _sw_version() -> str:
    """Versão do shell = hash do index.html BUILDADO. Muda a cada build (os assets re-hasheiam) →
    o sw.js muda → o browser detecta SW novo e auto-atualiza. ``dev`` quando não há build."""
    try:
        content = _SPA_INDEX.read_bytes() if _SPA_INDEX.is_file() else b"dev"
    except OSError:
        content = b"dev"
    return hashlib.sha256(content).hexdigest()[:12]


def _run_dict(run: Run) -> dict[str, object]:
    return {
        "id": run.id,
        "tenant": run.tenant,
        "repo": run.repo,
        "issue_id": run.issue_id,
        "agent": run.agent,
        "state": str(run.state),
        "attempt": run.attempt,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
    }


def _session_dict(session: Session) -> dict[str, object]:
    return {
        "id": session.id,
        "engine": str(session.engine),
        "native_session_id": session.native_session_id,
        "state": session.state,
    }


def _interaction_dict(it: Interaction) -> dict[str, object]:
    return {
        "id": it.id,
        "execution_id": it.execution_id,
        "kind": str(it.kind),
        "prompt": it.prompt,
        "options": it.options,
        "status": str(it.status),
        "answer": it.answer,
        "answered_by": it.answered_by,
    }


def _event_dict(e: SessionEvent) -> dict[str, object]:
    return {
        "id": e.id,
        "kind": e.kind,
        "text": e.text,
        "tool": e.tool,
        "at": e.at.isoformat(),
        "author": e.author,
    }


def _llm_dict(c: LlmCall) -> dict[str, object]:
    return {
        "run_id": c.run_id,
        "model": c.model,
        "tier": c.tier,
        "tokens_in": c.tokens_in,
        "tokens_out": c.tokens_out,
        "cost_usd": round(c.cost_usd, 6),
        "at": c.at.isoformat(),
    }


def _tool_usage_dict(u: ToolUsage) -> dict[str, object]:
    return {
        "total": u.total,
        "by_category": u.by_category,
        "efficiency": round(u.efficiency, 3) if u.efficiency is not None else None,
    }


async def _viewer(request: Request) -> HTMLResponse:
    # SPA buildado se existir; senão, viewer legado. Dados sempre exigem o bearer (via JS).
    if _SPA_INDEX.is_file():
        return HTMLResponse(_SPA_INDEX.read_text(encoding="utf-8"))
    return HTMLResponse(VIEWER_HTML)


async def _favicon(request: Request) -> Response:
    return Response(_FAVICON_SVG, media_type="image/svg+xml")


async def _manifest(request: Request) -> Response:  # PWA (público; não expõe dado)
    return Response(_MANIFEST_JSON, media_type="application/manifest+json")


async def _service_worker(request: Request) -> Response:  # PWA (público)
    sw = _SERVICE_WORKER_JS.replace("__SHELL_VERSION__", _sw_version())
    # no-cache: o browser SEMPRE revalida o sw.js (senão serviria o SW velho em cache e o
    # auto-update nunca dispararia). O conteúdo versionado faz o resto.
    return Response(
        sw, media_type="text/javascript", headers={"Cache-Control": "no-cache, max-age=0"}
    )


def shell_routes() -> list[BaseRoute]:
    """Rotas públicas do app-shell (SPA + PWA), compartilhadas pelo console e pelo setup."""
    routes: list[BaseRoute] = [
        Route("/", _viewer),
        Route("/favicon.svg", _favicon),
        Route("/favicon.ico", _favicon),
        Route("/manifest.webmanifest", _manifest),
        Route("/sw.js", _service_worker),
    ]
    if _SPA_ASSETS.is_dir():  # assets hasheados do vite (só montados quando há build)
        routes.append(Mount("/assets", app=StaticFiles(directory=str(_SPA_ASSETS))))
    return routes


_APPROVE_WORDS = {"aprovar", "approve", "allow", "sim", "yes", "ok"}


def _schedule_self_exit() -> None:
    """Agenda o encerramento do processo após a resposta HTTP. No Docker (restart: unless-stopped)
    o daemon volta no boot já lendo o ROBOTO_ENGINE/app_config salvo. os._exit é ABRUPTO de
    propósito (reinício): runs em voo viram zumbis e o stall-watchdog os re-enfileira."""
    import asyncio

    asyncio.get_event_loop().call_later(0.5, os._exit, 0)


def console_routes(
    store: Store,
    *,
    tenant: str,
    token: str,
    ttyd_base: str | None = None,
    hub: SessionHub | None = None,
    issues: Forge | None = None,
    default_repo: str = "",
    gateway: ModelGateway | None = None,
    decider: Decider | None = None,  # Jev p/ o gate de decomponibilidade do breakdown (#355)
    start_session: Callable[[Run, str], Awaitable[bool]] | None = None,
    budget_usd: float = 0.0,  # teto mensal de gasto de API (trilha L); 0 = sem teto
    wip_limit: int = 0,  # cap de runs ativos / backpressure (trilha J); 0 = sem limite
    live_models: LiveModels | None = None,  # switcher de modelo por etapa (hot-reload, trilha I)
    live_accounts: LiveAccounts | None = None,  # contas de provedor (multi-provedor, trilha O)
    # allowlist do secret-scan (H, #455): valores/arquivos PÚBLICOS que o scan deve ignorar (editáv.
    # pelo humano no cockpit). None = indisponível (cockpit-only sem motor) → rotas respondem 409.
    live_secret_allowlist: LiveSecretAllowlist | None = None,
    engine: str = "",  # ROBOTO_ENGINE: ""=sem motor → runs ficam na fila (aviso no cockpit, #277)
    issue_provider: str = "github",  # ROBOTO_ISSUE_PROVIDER: origem das issues (trilha P)
    # origens SELECIONÁVEIS (credencial presente): github/native sempre; SaaS só com cred (P)
    issue_providers_configured: Sequence[str] = ("github", "native"),
    forge: str = "github",  # ROBOTO_FORGE: code forge dos PR/CI/git (trilha Q) — github|gitlab
    forge_host: str = "",  # ROBOTO_FORGE_HOST: host self-hosted/Enterprise (Q2); "" = default forge
    # forges SELECIONÁVEIS (credencial presente): github sempre; gitlab só com token (Q5)
    forges_configured: Sequence[str] = ("github",),
    # repos do fleet (card "Repositórios do fleet", #455): valores BOOTADOS p/ o cálculo de
    # pending_restart (salvo no app_config ≠ o que subiu). `github_token_set` = há token do forge
    # configurado (a UI mostra "✓ definido" sem o segredo). PART 1 = HTTPS/token; SSH é depois.
    repos: Sequence[str] = (),
    github_token_set: bool = False,
    # transporte git com que o daemon BOOTOU (#455 PART 2): https (default) | ssh (deploy key). Base
    # do cálculo de pending_restart do transporte (salvo ≠ o que subiu no boot).
    git_transport: str = "https",
    # config de issue-backends com que o daemon BOOTOU (RF3): base do de→para que o cockpit edita e
    # do cálculo de `pending_restart` (salvo ≠ o que subiu no boot). None = sem SaaS configurado.
    issue_backends: IssueProvidersConfig | None = None,
    # getter HTTP do catálogo de modelos (injetável p/ teste); None = httpx real (lazy no boot).
    model_catalog_get: HttpGetter | None = None,
    # reinício do daemon (botão "Reiniciar para aplicar", #455): INJETÁVEL p/ teste (o default mata
    # o processo). None → self-exit agendado; no Docker (restart: unless-stopped) o daemon volta.
    restart_daemon: Callable[[], None] | None = None,
) -> list[BaseRoute]:
    def _unauthorized(request: Request) -> bool:
        return not token or request.headers.get("authorization") != f"Bearer {token}"

    # repos que o daemon RASTREIA (config.repos ∪ default). Despachar em repo FORA daqui era
    # inseguro: os laços/reconcile só tratam os rastreados → o run virava órfão e era deletado,
    # derrubando o processo ao gravar session_event (FK). O guard recusa cedo (#483).
    _allowed_repos = {r for r in (*repos, default_repo) if r}

    def _repo_not_tracked(repo: str) -> bool:
        return bool(_allowed_repos) and repo not in _allowed_repos

    async def _owned_run(request: Request) -> Run | None:
        run = await store.get_run(int(request.path_params["run_id"]))
        return run if run is not None and run.tenant == tenant else None  # isolamento (D17)

    async def healthz(request: Request) -> JSONResponse:
        # `engine` vazio → nenhum laço processa runs (ficam na fila); o front avisa (#277).
        # `autonomy` = modo atual (careful/normal/free) — a UI mostra o ícone no card do agente.
        return JSONResponse({
            "ok": True, "mode": "running", "engine": engine,
            "autonomy": os.environ.get("ROBOTO_AUTONOMY", "free"),
            "wip_limit": _wip_now(),  # paralelismo (J): 0 = sem limite; 1 = sequencial; N = máx N
        })

    async def autonomy_set(request: Request) -> JSONResponse:
        # régua de autonomia ao vivo (trilha O): persiste no app_config + aplica no os.environ (os
        # laços driver/refino leem de lá por tick → vale na hora). O gate por-ação (ROBOTO_APPROVAL)
        # é construído no boot → mudar o NÍVEL vale já p/ driver/DoR; p/ o gate por-ação, restart.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        level = str(payload.get("level", "")).strip() if isinstance(payload, dict) else ""
        if level not in (a.value for a in Autonomy):
            return JSONResponse({"error": f"nível inválido: {level!r}"}, status_code=400)
        os.environ["ROBOTO_AUTONOMY"] = level
        await store.set_app_config({"ROBOTO_AUTONOMY": level}, datetime.now(UTC))
        return JSONResponse({"autonomy": level})

    def _wip_now() -> int:
        # paralelismo (WIP, trilha J): quantos runs rodam EM PARALELO. 0 = sem limite; 1 =
        # sequencial (um por vez); N = no máx N concorrentes. Robusto a env sujo (não-dígito → 0).
        raw = os.environ.get("ROBOTO_WIP_LIMIT", "0")
        return int(raw) if raw.isdigit() else 0

    async def wip_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"wip_limit": _wip_now()})

    async def wip_set(request: Request) -> JSONResponse:
        # Persiste no app_config + aplica no os.environ (fonte única, como a autonomia). O laço LIVE
        # relê `ROBOTO_WIP_LIMIT` do env POR-TICK (runtime._wip_now) → vale NA HORA, sem restart.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        raw = payload.get("wip_limit") if isinstance(payload, dict) else None
        try:
            n = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return JSONResponse({"error": f"wip_limit inválido: {raw!r}"}, status_code=400)
        if n < 0:
            return JSONResponse({"error": f"wip_limit inválido: {n} (>= 0)"}, status_code=400)
        os.environ["ROBOTO_WIP_LIMIT"] = str(n)
        await store.set_app_config({"ROBOTO_WIP_LIMIT": str(n)}, datetime.now(UTC))
        return JSONResponse({"wip_limit": n})

    # flags booleanas do fleet, ao vivo (env → chave de app_config). close_minors = polir menores;
    # auto_merge = mergear PR aprovado+CI verde (inverte D7; default off).
    _FLAGS = {"close_minors": "ROBOTO_CLOSE_MINORS", "auto_merge": "ROBOTO_AUTO_MERGE"}

    def _flag_on(env_key: str) -> bool:
        return os.environ.get(env_key, "0") in ("1", "true", "yes")

    async def flags_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({name: _flag_on(env) for name, env in _FLAGS.items()})

    async def flags_set(request: Request) -> JSONResponse:
        # persiste no app_config + aplica no os.environ (os laços leem por-run/por-tick).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict) or not any(k in payload for k in _FLAGS):
            return JSONResponse({"error": f"flag inválida (use {list(_FLAGS)})"}, status_code=400)
        for name, env in _FLAGS.items():
            if name in payload:
                val = "1" if bool(payload.get(name)) else "0"
                os.environ[env] = val
                await store.set_app_config({env: val}, datetime.now(UTC))
        return JSONResponse({name: _flag_on(env) for name, env in _FLAGS.items()})

    # motor-binário (CLI): Claude Code × Codex × aider. É escolhido no BOOT (`config.engine`,
    # passado aqui como `engine`) porque cada motor é instanciado com wiring próprio (gate por-ação
    # e motor-gerente só existem no Claude Code). Trocar pela UI PERSISTE no app_config e vale no
    # PRÓXIMO restart (mesmo padrão do JEV) — NÃO troca o motor em execução. `engine` = em execução;
    # `os.environ["ROBOTO_ENGINE"]` = salvo (atualizado aqui → vira o valor do próximo boot).
    _ENGINE_OPTIONS = ("claude_code", "codex", "aider", "")  # "" = sem motor (runs ficam na fila)
    _ENGINE_VALID = frozenset((*_ENGINE_OPTIONS, "stub"))  # stub é de teste: aceito, mas fora da UI

    def _engine_state() -> dict[str, object]:
        saved = os.environ.get("ROBOTO_ENGINE", engine)
        return {
            "running": engine,  # motor instanciado no boot (imutável até restart)
            "saved": saved,  # valor persistido = o que sobe no próximo boot
            "options": list(_ENGINE_OPTIONS),
            "pending_restart": saved != engine,  # UI mostra "· exige restart" quando difere
        }

    async def engine_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_engine_state())

    async def engine_set(request: Request) -> JSONResponse:
        # persiste no app_config; vale no RESTART (o motor em execução já está instanciado).
        # Validação dura: só motores conhecidos. Não mexe no os.environ dos laços (inerte até boot).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        value = str(payload.get("engine", "")).strip() if isinstance(payload, dict) else ""
        if value not in _ENGINE_VALID:
            return JSONResponse({"error": f"motor inválido: {value!r}"}, status_code=400)
        os.environ["ROBOTO_ENGINE"] = value
        await store.set_app_config({"ROBOTO_ENGINE": value}, datetime.now(UTC))
        return JSONResponse(_engine_state())

    async def restart(request: Request) -> JSONResponse:
        # Reinicia o daemon p/ aplicar config que exige restart (motor/forge/origem/de→para): o
        # processo encerra e o Docker (restart: unless-stopped) o traz de volta lendo o app_config
        # salvo. `restart_daemon` é injetável p/ teste; o default agenda o self-exit.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        (restart_daemon or _schedule_self_exit)()  # injeção p/ teste; default = self-exit agendado
        return JSONResponse({"restarting": True})

    # origem das issues (trilha P): github × native × SaaS (jira/monday/trello). Escolhida no BOOT
    # (`config.issue_provider`, passado aqui como `issue_provider`) — cada backend é instanciado com
    # wiring próprio. Trocar pela UI PERSISTE no app_config e vale no PRÓXIMO restart (como o motor
    # e o JEV) — NÃO troca a origem em execução. `issue_provider` = em execução; app_config = salvo.
    # SELECIONÁVEIS = `issue_providers_configured` (github/native sempre; cada SaaS só com cred
    # presente). Um SaaS sem credencial aparece no roadmap mas é recusado com 400 (dica de cred).
    _ISSUE_PROVIDER_ACTIVE = tuple(issue_providers_configured)  # selecionáveis AGORA (com cred)
    _ISSUE_PROVIDER_OPTIONS = ("github", "native", "jira", "monday", "trello")  # roadmap completo

    def _issue_provider_state() -> dict[str, object]:
        saved = os.environ.get("ROBOTO_ISSUE_PROVIDER", issue_provider)
        return {
            "running": issue_provider,  # origem instanciada no boot (imutável até restart)
            "saved": saved,  # valor persistido = o que sobe no próximo boot
            "options": list(_ISSUE_PROVIDER_OPTIONS),  # roadmap completo (p/ renderizar todas)
            "configured": list(_ISSUE_PROVIDER_ACTIVE),  # as que o cockpit pode SELECIONAR agora
            "pending_restart": saved != issue_provider,  # UI mostra "· exige restart" quando difere
        }

    async def issue_provider_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_issue_provider_state())

    # dica de credencial por SaaS: o que o operador precisa setar p/ habilitar a origem.
    _SAAS_CRED_HINT = {
        "jira": "defina JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN e reinicie",
        "monday": "defina MONDAY_API_TOKEN e reinicie",
        "trello": "defina TRELLO_KEY, TRELLO_TOKEN e reinicie",
    }

    async def issue_provider_set(request: Request) -> JSONResponse:
        # persiste no app_config; vale no RESTART (a origem em execução já está instanciada).
        # Validação dura: só origens COM credencial são aceitas. SaaS conhecido sem credencial → 400
        # com a dica das env vars; slug totalmente desconhecido → 400 genérico.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        value = str(payload.get("value", "")).strip() if isinstance(payload, dict) else ""
        if value not in _ISSUE_PROVIDER_ACTIVE:
            if value in _SAAS_CRED_HINT:
                return JSONResponse(
                    {"error": f"origem {value!r} sem credenciais configuradas — "
                              f"{_SAAS_CRED_HINT[value]}"},
                    status_code=400,
                )
            return JSONResponse(
                {"error": f"origem inválida: {value!r} (use {list(_ISSUE_PROVIDER_ACTIVE)})"},
                status_code=400,
            )
        os.environ["ROBOTO_ISSUE_PROVIDER"] = value
        await store.set_app_config({"ROBOTO_ISSUE_PROVIDER": value}, datetime.now(UTC))
        return JSONResponse(_issue_provider_state())

    # code forge dos PR/CI/git (trilha Q, #456): github × gitlab. EIXO SEPARADO da origem da issue
    # (issue⊥PR, §8.7) — espelha EXATAMENTE o controle de origem acima. Escolhido no BOOT
    # (`config.forge`, aqui `forge`); trocar PERSISTE no app_config e vale no PRÓXIMO restart (o
    # forge em execução já foi instanciado). `forge` = em execução; app_config = salvo.
    # SELECIONÁVEIS = `forges_configured` (github sempre; gitlab só com credencial — fiação Q5). Um
    # forge sem credencial aparece no roadmap mas é recusado com 400 (dica de credencial).
    _FORGE_ACTIVE = tuple(forges_configured)  # selecionáveis AGORA (com credencial)
    _FORGE_OPTIONS = ("github", "gitlab")  # roadmap completo (p/ renderizar todas)
    _FORGE_CRED_HINT = {"gitlab": "defina GITLAB_TOKEN/GITLAB_HOST e reinicie (Q5)"}

    def _forge_state() -> dict[str, object]:
        # credencial git do forge (#455): MORA neste card junto do seletor. `token_set` = há token
        # forge configurado (GITHUB_API_TOKEN — o campo que a UI edita; selado em repouso, nunca
        # ecoado). `transport` = https (default, token) | ssh (deploy key); `ssh_key_set` = há chave
        # privada (segredo, nunca ecoada); `ssh_public_key` = a pública (texto, seguro de expor).
        saved = os.environ.get("ROBOTO_FORGE", forge)
        saved_transport = os.environ.get("ROBOTO_GIT_TRANSPORT", "https")
        saved_transport = saved_transport if saved_transport in ("https", "ssh") else "https"
        # pending se o forge OU o transporte divergir do que o daemon bootou (transporte exige
        # restart — a fiação do GIT_SSH_COMMAND é lida no boot).
        pending = saved != forge or saved_transport != git_transport
        return {
            "running": forge,  # forge instanciado no boot (imutável até restart)
            "saved": saved,  # valor persistido = o que sobe no próximo boot
            "options": list(_FORGE_OPTIONS),  # roadmap completo (p/ renderizar todos)
            "configured": list(_FORGE_ACTIVE),  # os que o cockpit pode SELECIONAR agora
            "token_set": bool(os.environ.get("GITHUB_API_TOKEN")),  # token do forge presente
            "transport": saved_transport,  # https (default) | ssh (deploy key)
            "ssh_key_set": bool(os.environ.get("ROBOTO_SSH_PRIVATE_KEY")),  # privada presente
            "ssh_public_key": os.environ.get("ROBOTO_SSH_PUBLIC_KEY", ""),  # pública (expõe)
            "pending_restart": pending,  # UI mostra "· exige restart" quando difere
        }

    async def forge_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_forge_state())

    async def forge_set(request: Request) -> JSONResponse:
        # persiste no app_config; vale no RESTART (o forge em execução já está instanciado).
        # Validação dura: só forges COM credencial. gitlab sem credencial → 400 com a dica das env
        # vars (Q5); slug desconhecido → 400 genérico. GANHA a CREDENCIAL git (#455): `token`
        # (GITHUB_API_TOKEN), `transport` (https|ssh) e `ssh_private_key` (OpenSSH sem senha) são
        # OPCIONAIS — só gravados quando presentes; tudo num set_app_config. NUNCA ecoa o segredo.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        value = str(payload.get("value", "")).strip()
        if value not in _FORGE_ACTIVE:
            if value in _FORGE_CRED_HINT:
                return JSONResponse(
                    {"error": f"forge {value!r} sem credenciais configuradas — "
                              f"{_FORGE_CRED_HINT[value]}"},
                    status_code=400,
                )
            return JSONResponse(
                {"error": f"forge inválido: {value!r} (use {list(_FORGE_ACTIVE)})"},
                status_code=400,
            )
        # transporte git (#455): opcional; só https|ssh. Ausente = não mexe no transporte.
        transport = payload.get("transport")
        if transport is not None and transport not in ("https", "ssh"):
            return JSONResponse(
                {"error": f"transporte inválido: {transport!r} (use https ou ssh)"},
                status_code=400,
            )
        config_patch: dict[str, str] = {"ROBOTO_FORGE": value}
        token = payload.get("token")
        if isinstance(token, str) and token.strip():
            config_patch["GITHUB_API_TOKEN"] = token
        if transport is not None:
            config_patch["ROBOTO_GIT_TRANSPORT"] = transport
        # chave privada COLADA pelo operador (opcional): persiste selada + a pública derivada p/
        # exibir. NUNCA ecoamos a privada. Inválida → 400 nomeando o campo.
        ssh_private = payload.get("ssh_private_key")
        if isinstance(ssh_private, str) and ssh_private.strip():
            from cryptography.hazmat.primitives import serialization

            try:
                loaded = serialization.load_ssh_private_key(ssh_private.encode(), password=None)
            except (ValueError, TypeError):
                return JSONResponse(
                    {"error": "chave SSH privada inválida (espere OpenSSH sem senha)"},
                    status_code=400,
                )
            config_patch["ROBOTO_SSH_PRIVATE_KEY"] = ssh_private
            # deriva a pública da própria chave (fonte de verdade) p/ exibir no cockpit.
            pub = loaded.public_key().public_bytes(
                serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
            ).decode()
            config_patch["ROBOTO_SSH_PUBLIC_KEY"] = f"{pub} roboto-fleet"
        for key, val in config_patch.items():
            os.environ[key] = val
        await store.set_app_config(config_patch, datetime.now(UTC))
        return JSONResponse(_forge_state())  # nunca ecoa o token nem a chave privada

    async def forge_ssh_keygen(request: Request) -> JSONResponse:
        # Gera um par SSH Ed25519 NOVO (#455): persiste a privada (selada em repouso) + a pública no
        # app_config E no os.environ, e devolve SÓ a pública (NUNCA a privada). O operador cadastra
        # pública como Deploy key (escrita) no repo e escolhe o transporte SSH. MORA no card forge.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from roboto.app.ssh_key import generate_ed25519

        private, public = generate_ed25519()
        when = datetime.now(UTC)
        patch = {"ROBOTO_SSH_PRIVATE_KEY": private, "ROBOTO_SSH_PUBLIC_KEY": public}
        for key, value in patch.items():
            os.environ[key] = value
        await store.set_app_config(patch, when)
        return JSONResponse({"public_key": public})  # a privada NUNCA sai daqui

    # VS Code web (code-server, #455): Ligar/Abrir/Desligar o container que edita o /work do motor
    # DIRETO do cockpit (sem terminal). O container `app` tem o docker CLI + o socket do host (já
    # sobe irmãos em service_provision) → o daemon gerencia o code-server via docker. NÃO precisa de
    # motor — só docker; sem docker, os handlers devolvem o Err degradado (não crasham). A senha
    # NUNCA é ecoada (fica só nos args do `docker run`).

    async def vscode_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(vscode_status())  # {"running": bool, "url": str}

    async def vscode_start_route(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        res = vscode_start()
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=500)
        return JSONResponse(res.value)  # status novo ({"running", "url"})

    async def vscode_stop_route(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        res = vscode_stop()
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=500)
        return JSONResponse(res.value)

    # repositórios do fleet (card "Repositórios do fleet", #455): QUAIS repos o fleet acompanha
    # (poll/refino/PRs). Mesmo padrão do motor/forge: o daemon lê ROBOTO_REPOS/ROBOTO_DEFAULT_REPO
    # no BOOT, então editar aqui PERSISTE no app_config e vale no PRÓXIMO restart (`repos`/
    # `default_repo` = os valores bootados). A CREDENCIAL git do forge (token + transporte + SSH)
    # MUDOU de card: agora mora no "Code forge" (via /forge). Aqui é SÓ a lista de repos + default.

    def _saved_repos() -> list[str]:
        """Repos SALVOS = ROBOTO_REPOS do os.environ (vírgula, trim, não-vazios). Vazio → o default
        (espelha o fallback do config: ``repos or {default_repo}``)."""
        raw = os.environ.get("ROBOTO_REPOS", "")
        parsed = [p.strip() for p in raw.split(",") if p.strip()]
        if parsed:
            return parsed
        default = os.environ.get("ROBOTO_DEFAULT_REPO", default_repo).strip()
        return [default] if default else []

    def _repos_state() -> dict[str, object]:
        saved_default = os.environ.get("ROBOTO_DEFAULT_REPO", default_repo).strip()
        saved = _saved_repos()
        # pending se o conjunto salvo OU o default divergir do que o daemon bootou (compara repos
        # como set — a ordem não importa; default comparado direto). A credencial git (token/
        # transporte/SSH) mudou pro card "Code forge" (/forge) — não entra mais no estado de repos.
        pending = set(saved) != set(repos) or saved_default != default_repo
        return {
            "repos": saved,
            "default": saved_default,
            "options_source": "manual",  # origem da lista: manual (futuro: descoberta via forge)
            "pending_restart": pending,
        }

    async def repos_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_repos_state())

    async def repos_set(request: Request) -> JSONResponse:
        # persiste no app_config + os.environ; vale no RESTART (o daemon leu os repos no boot).
        # Validação dura: cada origin normaliza via normalize_repo (inválida → 400 nomeando-a);
        # ≥1 repo e o default ∈ conjunto normalizado. A CREDENCIAL git (token/transporte/SSH) MUDOU
        # pro card "Code forge" (/forge) — aqui o PUT aceita SÓ {repos, default}.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        raw_repos = payload.get("repos", [])
        if not isinstance(raw_repos, list):
            return JSONResponse({"error": "repos deve ser uma lista de origins"}, status_code=400)
        normalized: list[str] = []
        for origin in raw_repos:
            try:
                canon = normalize_repo(str(origin))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            if canon not in normalized:  # dedupe preservando a ordem
                normalized.append(canon)
        if not normalized:
            return JSONResponse(
                {"error": "informe ao menos 1 repositório"}, status_code=400
            )
        try:
            default_canon = normalize_repo(str(payload.get("default", "")))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if default_canon not in normalized:
            return JSONResponse(
                {"error": f"o padrão {default_canon!r} precisa estar na lista de repositórios"},
                status_code=400,
            )
        config_patch: dict[str, str] = {
            "ROBOTO_REPOS": ",".join(normalized),
            "ROBOTO_DEFAULT_REPO": default_canon,
        }
        for key, value in config_patch.items():
            os.environ[key] = value
        await store.set_app_config(config_patch, datetime.now(UTC))
        return JSONResponse(_repos_state())

    # de→para de status POR-SaaS (RF3): o board de cada SaaS nomeia seus status à sua maneira
    # (ex.: "Working on it" no Monday) e o cockpit mapeia nome-nativo → slug canônico do fleet. O
    # SALVO (``<PROVIDER>_STATUS_MAP`` no os.environ) é o que o PRÓXIMO boot usa; o daemon EM
    # EXECUÇÃO já instanciou o adapter com o mapa do boot (``issue_backends``) — por isso mudar aqui
    # PERSISTE e vale no restart (mesmo padrão do motor/origem). GitHub/native não têm de→para
    # configurável (labels canônicas), então só jira/monday/trello aparecem.
    _STATUS_MAP_SAAS = ("jira", "monday", "trello")
    _STATUS_MAP_ENV = {
        "jira": "JIRA_STATUS_MAP",
        "monday": "MONDAY_STATUS_MAP",
        "trello": "TRELLO_STATUS_MAP",
    }
    _STATUS_MAP_DEFAULT = {
        "jira": JIRA_DEFAULT_STATUS_MAP,
        "monday": MONDAY_DEFAULT_STATUS_MAP,
        "trello": TRELLO_DEFAULT_STATUS_MAP,
    }
    # colunas do Monday (ids do board): env key → campo de `issue_backends` (base do restart).
    _MONDAY_COLUMN_ENV = {
        "status": "MONDAY_STATUS_COLUMN",
        "labels": "MONDAY_LABELS_COLUMN",
        "people": "MONDAY_PEOPLE_COLUMN",
        "body": "MONDAY_BODY_COLUMN",
    }
    _VALID_SLUGS = frozenset(s.value for s in StatusCanonico)
    # SaaS com de→para editável = configurados ∩ {jira,monday,trello}, preservando a ordem canônica.
    _configured_status_saas = tuple(
        s for s in _STATUS_MAP_SAAS if s in set(issue_providers_configured)
    )

    def _saved_status_map(provider: str) -> dict[str, str]:
        """Mapa SALVO (native→slug) = JSON do os.environ da chave do provedor (vazio → {})."""
        raw = os.environ.get(_STATUS_MAP_ENV[provider], "")
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}

    def _booted_status_map(provider: str) -> dict[str, str]:
        """Mapa com que o daemon BOOTOU (de `issue_backends`), já como native→slug (str)."""
        if issue_backends is None:
            return {}
        booted = getattr(issue_backends, f"{provider}_status_map", {})
        return {str(k): str(v) for k, v in dict(booted).items()}

    def _monday_saved_columns() -> dict[str, str]:
        return {field: os.environ.get(env, "") for field, env in _MONDAY_COLUMN_ENV.items()}

    def _monday_booted_columns() -> dict[str, str]:
        if issue_backends is None:
            return {field: "" for field in _MONDAY_COLUMN_ENV}
        return {
            "status": issue_backends.monday_status_column,
            "labels": issue_backends.monday_labels_column,
            "people": issue_backends.monday_people_column,
            "body": issue_backends.monday_body_column,
        }

    def _issue_status_map_state() -> dict[str, object]:
        providers: dict[str, object] = {}
        for provider in _configured_status_saas:
            saved = _saved_status_map(provider)
            default = {k: v.value for k, v in _STATUS_MAP_DEFAULT[provider].items()}
            pending = saved != _booted_status_map(provider)
            entry: dict[str, object] = {
                "map": saved,
                "default": default,
                "pending_restart": pending,
            }
            if provider == "monday":
                columns = _monday_saved_columns()
                entry["columns"] = columns
                # pending se o mapa OU qualquer coluna divergir do boot
                entry["pending_restart"] = pending or columns != _monday_booted_columns()
            providers[provider] = entry
        return {"providers": providers}

    async def issue_status_map_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_issue_status_map_state())

    async def issue_status_map_set(request: Request) -> JSONResponse:
        # persiste no app_config + os.environ; vale no RESTART (o adapter em execução já tem o
        # mapa do boot). Validação dura: provedor configurado; VALORES do mapa = slugs canônicos;
        # nativas não-vazias e únicas (mapa vazio é permitido = "zero regras", cai no default).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        provider = str(payload.get("provider", "")).strip()
        if provider not in _configured_status_saas:
            return JSONResponse(
                {"error": f"provedor inválido: {provider!r} "
                          f"(use {list(_configured_status_saas)})"},
                status_code=400,
            )
        raw_map = payload.get("map", {})
        if not isinstance(raw_map, dict):
            return JSONResponse({"error": "map deve ser um objeto native→slug"}, status_code=400)
        natives: list[str] = []
        clean: dict[str, str] = {}
        for native, slug in raw_map.items():
            name = str(native).strip()
            if not name:
                return JSONResponse(
                    {"error": "nome de status nativo vazio (toda linha precisa de um nome)"},
                    status_code=400,
                )
            if name in natives:
                return JSONResponse(
                    {"error": f"status nativo duplicado: {name!r}"}, status_code=400
                )
            value = str(slug).strip()
            if value not in _VALID_SLUGS:
                return JSONResponse(
                    {"error": f"slug canônico inválido: {value!r} "
                              f"(válidos: {sorted(_VALID_SLUGS)})"},
                    status_code=400,
                )
            natives.append(name)
            clean[name] = value
        when = datetime.now(UTC)
        serialized = json.dumps(clean, ensure_ascii=False)
        os.environ[_STATUS_MAP_ENV[provider]] = serialized
        await store.set_app_config({_STATUS_MAP_ENV[provider]: serialized}, when)
        if provider == "monday":
            raw_cols = payload.get("columns", {})
            cols = raw_cols if isinstance(raw_cols, dict) else {}
            for field, env in _MONDAY_COLUMN_ENV.items():
                col_value = str(cols.get(field, "")).strip()
                os.environ[env] = col_value
                await store.set_app_config({env: col_value}, when)
        return JSONResponse(_issue_status_map_state())

    async def costs(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        calls = await store.llm_calls(tenant, 100)
        tokens = sum(c.tokens_in + c.tokens_out for c in calls)
        cost = sum(c.cost_usd for c in calls)
        agg: dict[int, list[float]] = {}  # run_id -> [tokens, cost] (Fatia 4: custo por execução)
        for c in calls:
            if c.run_id is None:
                continue
            acc = agg.setdefault(c.run_id, [0.0, 0.0])
            acc[0] += c.tokens_in + c.tokens_out
            acc[1] += c.cost_usd
        by_execution = [
            {"run_id": rid, "tokens": int(t[0]), "cost_usd": round(t[1], 6)}
            for rid, t in sorted(agg.items(), reverse=True)
        ]
        # orçamento (trilha L): gasto do MÊS corrente vs teto. Determinístico, não bloqueante.
        month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        spent_month = await store.spend_since(tenant, month_start)
        bud = assess_budget(spent_month, budget_usd)
        return JSONResponse(
            {
                "calls": [_llm_dict(c) for c in calls],
                "totals": {"tokens": tokens, "cost_usd": cost},
                "by_execution": by_execution,
                "budget": {
                    "spent_usd": round(bud.spent_usd, 6),
                    "cap_usd": bud.cap_usd,
                    "pct": bud.pct,
                    "alert": bud.alert,
                    "over": bud.over,
                    "month_start": month_start.isoformat(),
                },
            }
        )

    async def overview(request: Request) -> JSONResponse:
        # monitor da frota (trilha M): saúde operacional num golpe — runs por estado, dead-letters,
        # saúde de orçamento. Determinístico (sem LLM); a verdade segue na issue+git.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        raw = await store.count_runs_by_state(tenant)
        by_state = {str(s): raw.get(str(s), 0) for s in RunState}  # zero-fill p/ UI estável
        total = sum(by_state.values())
        active = by_state[str(RunState.RUNNING)] + by_state[str(RunState.VERIFYING)]
        dead_letters = len(await store.list_dead_letter(tenant))
        month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        bud = assess_budget(await store.spend_since(tenant, month_start), budget_usd)
        # saúde da frota (#476): runs parados/zumbis, precisam de humano, falhas por categoria —
        # o MESMO relatório do tick de saúde, pro cockpit mostrar num golpe.
        from roboto.app.fleet_health import collect_health_report, report_to_json
        health = report_to_json(await collect_health_report(store, tenant, datetime.now(UTC)))
        return JSONResponse(
            {
                "by_state": by_state,
                "total": total,
                "active": active,
                "health": health,  # #476: parados/humano/categorias de falha
                "wip_limit": wip_limit,  # backpressure (J): 0 = sem limite
                "queued": by_state[str(RunState.QUEUED)],
                "waiting": by_state[str(RunState.WAITING)],
                "failed": by_state[str(RunState.FAILED)],
                "done": by_state[str(RunState.DONE)],
                "dead_letters": dead_letters,
                "budget": {
                    "spent_usd": round(bud.spent_usd, 6),
                    "cap_usd": bud.cap_usd,
                    "pct": bud.pct,
                    "alert": bud.alert,
                    "over": bud.over,
                },
            }
        )

    async def env_metrics(request: Request) -> JSONResponse:
        # Monitor de AMBIENTE (#467): disco/CPU/memória + uso do docker num golpe. Determinístico
        # (sem LLM); read-only e barato. O dono precisa ver a máquina chegando no limite ANTES de
        # estourar (o disco encheu a 92% e matou a CI). O `docker system df` roda num thread (o
        # subproc bloqueia) p/ não travar o loop; TODO bloco degrada p/ null (a rota nunca 500).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        snapshot = await asyncio.to_thread(collect_env_metrics)
        payload = snapshot.to_dict()
        # última limpeza do agente de higiene (#472): blob JSON {at, freed_gb, summary} gravado pelo
        # process_hygiene_tick no app_config. null = nunca rodou. O Monitor mostra "🧹 Última
        # limpeza…". Best-effort: JSON corrompido/ausente → null (a rota nunca 500).
        last_gc: object = None
        cfg = await store.get_app_config()
        raw_gc = cfg.get("HYGIENE_LAST_RUN", "")
        if raw_gc:
            try:
                last_gc = json.loads(raw_gc)
            except ValueError:
                last_gc = None
        payload["last_gc"] = last_gc
        from roboto import __version__

        payload["version"] = __version__  # versão corrente da instância (auto-update #501)
        return JSONResponse(payload)

    async def list_executions(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        # paginação + busca (torre de controle): limit/offset p/ "carregar mais"; q busca por nº da
        # ISSUE OU da EXECUÇÃO no servidor (acha em TODOS os runs, não só na página carregada).
        qp = request.query_params
        try:
            limit = min(max(int(qp.get("limit", "100")), 1), 200)
            offset = max(int(qp.get("offset", "0")), 0)
        except ValueError:
            limit, offset = 100, 0
        q = qp.get("q", "").strip() or None
        runs = await store.list_runs(tenant, limit, offset=offset, q=q)
        # PR→issue-mãe (#455): runs `review`/`correct` têm issue_id = nº do PR. Resolve o PR p/ a
        # issue de QUEM o abriu (run com execution_pr.number == nº) → o mapa agrupa sob a issue-mãe,
        # não num "#PR" solto. Bulk (1 query), não N. Só vale se a issue-mãe está na mesma página.
        prs = await store.execution_prs([r.id for r in runs])
        pr_to_issue = {pr.number: r.issue_id for r in runs if (pr := prs.get(r.id)) is not None}
        # "ao vivo": a sessão interativa (co-piloto/resolução) é rastreada pelo hub, não pela
        # máquina de estado do run — que fica "queued". Expõe o sinal p/ a UI mostrar "ao vivo".
        items = []
        for r in runs:
            d = _run_dict(r)
            d["live"] = hub is not None and hub.get(r.id) is not None
            if r.agent in ("review", "correct") and r.issue_id.isdigit():
                parent = pr_to_issue.get(int(r.issue_id))
                if parent is not None and parent != r.issue_id:
                    d["parent_issue"] = parent
            items.append(d)
        return JSONResponse({"executions": items})

    async def execution_detail(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        sessions = await store.sessions_for_execution(run.id)
        interactions = await store.interactions_for_execution(run.id)
        tokens, cost = await store.cost_for_execution(run.id)  # custo da execução (Fatia 4)
        usage = summarize(await store.tool_counts_for_execution(run.id))  # comportamento (Trilha F)
        # risco (jev-guard, H): determinístico pelos arquivos do diff cacheado — sem recomputar git
        pr = await store.get_execution_pr(run.id)
        risk = assess_risk(files_from_diff(pr.diff)) if pr is not None else assess_risk([])
        live = hub is not None and hub.get(run.id) is not None  # co-piloto só em sessão interativa
        # secret_blocked (H): run falhou barrado pelo secret-scan → UI oferece o override humano
        ev = await store.session_events(run.id, 0, 500)
        # caminhos barrados (#455): do ÚLTIMO bloqueio, p/ a UI mostrar e a liberação por-caminho.
        secret_paths: list[str] = []
        secret_blocked = False
        # já liberado (override humano durável) → NÃO oferece de novo. O evento `🔒 ... bloqueou` é
        # append-only e FICA no histórico; sem este guard o balão reaparecia e o operador "liberava"
        # em loop pro MESMO arquivo, mesmo o re-run falhando por outro motivo (ex.: OAuth). #455
        secret_allowed = await store.is_secret_allowed(run.id)
        for e in ev:
            if "secret-scan" in e.text and "bloqueou" in e.text:
                secret_blocked = run.state is RunState.FAILED and not secret_allowed
                secret_paths = paths_from_block_text(e.text)
        return JSONResponse(
            {
                "execution": _run_dict(run),
                "sessions": [_session_dict(s) for s in sessions],
                "interactions": [_interaction_dict(i) for i in interactions],
                "cost": {"tokens": tokens, "cost_usd": round(cost, 6)},
                "tool_usage": _tool_usage_dict(usage),
                "risk": {"level": risk.level, "reasons": risk.reasons},
                "live": live,
                "secret_blocked": secret_blocked,
                "secret_paths": secret_paths if secret_blocked else [],
            }
        )

    async def pending_interactions(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        items = await store.pending_interactions(tenant, 100)
        return JSONResponse({"interactions": [_interaction_dict(i) for i in items]})

    async def answer_interaction(request: Request) -> JSONResponse:
        # Responder HITL pelo cockpit (Fatia 3) — mesmo answer_interaction do Telegram (1ª vence).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        iid = int(request.path_params["interaction_id"])
        it = await store.get_interaction(iid)
        if it is None or it.tenant != tenant:  # isolamento por empresa (D17)
            return JSONResponse({"error": "not found"}, status_code=404)
        body = await request.json()
        answer = str(body.get("answer", "")).strip() if isinstance(body, dict) else ""
        if not answer:
            return JSONResponse({"error": "answer vazio"}, status_code=400)
        accepted = await store.answer_interaction(iid, answer, "console", datetime.now(UTC))
        # Co-piloto (Fatia 5): se for aprovação de ferramenta, acorda o can_use_tool que espera.
        if accepted and hub is not None and it.kind is InteractionKind.APPROVAL:
            live = hub.get(it.execution_id)
            if live is not None:
                live.resolve_approval(iid, answer.strip().lower() in _APPROVE_WORDS)
        return JSONResponse(
            {"id": iid, "accepted": accepted, "status": "answered" if accepted else str(it.status)}
        )

    async def steer_message(request: Request) -> JSONResponse:
        # Co-piloto (Fatia 5): manda uma mensagem p/ a sessão VIVA do motor (steer a qualquer hora).
        # Se ainda NÃO há sessão viva, abre uma sob demanda (liga o driver interativo) usando esta
        # mensagem como prompt inicial — é o que faz "conversar com a sessão viva" funcionar.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        body = await request.json()
        text = str(body.get("text", "")).strip() if isinstance(body, dict) else ""
        if not text:
            return JSONResponse({"error": "text vazio"}, status_code=400)
        # registra a mensagem do humano no thread (kind "user") — o chat mostra os dois lados
        await store.append_session_event(
            run.tenant, run.id, "user", datetime.now(UTC), text=text, author="human"
        )
        live = hub.get(run.id) if hub is not None else None
        if live is not None:  # sessão já viva: enfileira o steer p/ o próximo turno
            await live.steer(text)
            return JSONResponse({"ok": True, "live": True})
        if start_session is None:  # driver interativo não disponível (ex.: motor stub)
            return JSONResponse({"error": "sessão não está viva"}, status_code=409)
        started = await start_session(run, text)
        if not started:  # ocupado pelo ciclo automático — não abrir 2 motores no mesmo workdir
            return JSONResponse(
                {
                    "error": "run ocupado pelo ciclo automático; "
                    "aguarde ou cancele p/ abrir a sessão viva"
                },
                status_code=409,
            )
        return JSONResponse({"ok": True, "live": True, "started": True}, status_code=202)

    async def interrupt_session(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        live = hub.get(run.id) if hub is not None else None
        if live is None:
            return JSONResponse({"error": "sessão não está viva"}, status_code=409)
        live.request_interrupt()
        return JSONResponse({"ok": True})

    async def end_session(request: Request) -> JSONResponse:
        # Encerrar a sessão viva (co-piloto): acaba a conversa; o driver sai do laço e fecha.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        live = hub.get(run.id) if hub is not None else None
        if live is None:
            return JSONResponse({"error": "sessão não está viva"}, status_code=409)
        live.request_end()
        return JSONResponse({"ok": True})

    async def cancel(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        await store.set_state(run.id, RunState.FAILED, datetime.now(UTC))
        return JSONResponse({"id": run.id, "state": str(RunState.FAILED)})

    async def retry(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        await store.set_state(run.id, RunState.QUEUED, datetime.now(UTC), attempt=run.attempt + 1)
        return JSONResponse({"id": run.id, "state": str(RunState.QUEUED)})

    async def allow_secret_action(request: Request) -> JSONResponse:
        # Liberar FALSO-POSITIVO do secret-scan (H/B, #455): ação AUDITADA, humana e inline na
        # timeline. Para cada arquivo barrado, adiciona uma entrada de allowlist POR CAMINHO
        # (durável — runs futuros passam no scan naturalmente; allowlist por PATH, nunca o valor
        # cru). Emite o evento 🔓 na própria conversa (item da timeline que o operador pediu),
        # mantém o override one-time (seguro p/ o re-run) e reenfileira o run.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        when = datetime.now(UTC)
        # caminhos barrados: do ÚLTIMO bloqueio do secret-scan no feed do run.
        paths: list[str] = []
        for e in await store.session_events(run.id, 0, 500):
            if "secret-scan" in e.text and "bloqueou" in e.text:
                paths = paths_from_block_text(e.text)
        # allowlist por CAMINHO (durável): sem motor não há allowlist — degrada claro (409).
        if paths and live_secret_allowlist is None:
            return JSONResponse(
                {"error": "allowlist indisponível (sem motor) — não dá p/ liberar por caminho"},
                status_code=409,
            )
        for p in paths:
            await live_secret_allowlist.add({  # type: ignore[union-attr]  # None tratado acima
                "path": p,
                "note": f"liberado como público (falso-positivo) no run #{run.id}",
            })
        onde = ", ".join(paths) if paths else "o arquivo barrado"
        # ESTE é o item da timeline (kind 'message'): a liberação vira parte da conversa/processo.
        await store.append_session_event(
            run.tenant, run.id, "message", when,
            text=(
                f"🔓 falso-positivo liberado: {onde} marcado(s) como público(s) na allowlist — "
                "reprocessando o push."
            ),
            author="human",
        )
        await store.allow_secret(run.id, when)  # override one-time: garante o re-run imediato
        await store.set_state(run.id, RunState.QUEUED, when, attempt=run.attempt + 1)
        return JSONResponse({"id": run.id, "state": str(RunState.QUEUED)})

    async def revert(request: Request) -> JSONResponse:
        # H (recuperação git-first): enfileira um run `agent='revert'` que o daemon pega p/ reverter
        # o PR desta execução e reabrir a issue (merge continua humano). Liga o PR ao run de revert.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        pr = await store.get_execution_pr(run.id)
        if pr is None:
            return JSONResponse(
                {"error": "esta execução não tem PR para reverter"}, status_code=409
            )
        when = datetime.now(UTC)
        ev = GithubEvent(
            tenant=tenant, repo=run.repo, issue_id=run.issue_id, agent="revert",
            idempotency_key=f"revert:{run.repo}:{pr.number}:{when.isoformat()}",
            origin_chat_id=run.origin_chat_id,
        )
        revert_run, _ = await store.insert_run_if_absent(ev, when)
        await store.set_execution_pr(revert_run.id, pr.number, pr.url, pr.diff, when)
        return JSONResponse({"run_id": revert_run.id, "reverting_pr": pr.number})

    async def terminal(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        # anexa NA tmux por-run (ttyd -a url-arg): você vê/opera a sessão REAL do motor. Se a sessão
        # não existir (modo sdk / sem chat aberto), o wrapper do ttyd cai no terminal padrão.
        url = f"{ttyd_base.rstrip('/')}/?arg={session_name(run.id)}" if ttyd_base else None
        return JSONResponse(
            {"terminal_url": url, "note": "terminal da sessão viva (tmux por-run); anexa no motor"}
        )

    async def events_stream(request: Request) -> Response:
        # Feed ao vivo (SSE, Fatia 2): backlog + novos eventos do motor. Bearer + isolamento (D17).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        run_id = run.id

        async def gen() -> AsyncIterator[bytes]:
            cursor = 0
            while not await request.is_disconnected():
                for e in await store.session_events(run_id, cursor, 200):
                    cursor = e.id
                    yield f"data: {json.dumps(_event_dict(e))}\n\n".encode()
                yield b": ping\n\n"  # heartbeat: mantem a conexao viva entre polls
                await asyncio.sleep(1.0)

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def issue_events(request: Request) -> JSONResponse:
        # thread-por-issue (conversa-frota, fatia 7): o feed CONTÍNUO de todos os runs de uma issue
        # (refino→impl→review), em ordem cronológica. Cada evento traz execution_id → a UI marca a
        # fronteira de fase; `phases` mapeia run_id → agente p/ rotular. Histórico (snapshot).
        # Regressão: a Route sumiu num merge (restaurada no #366) — o front chamava e levava 404.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        issue_id = str(request.path_params["number"])
        events = await store.issue_events(tenant, issue_id, 0, 2000)
        # phases: run_id → {agent, state, tokens, cost_usd} (OBJETO — o front usa p/ rotular a fase,
        # tingir o avatar e mostrar custo por fase). Era só `r.agent` (string): o front passou a
        # esperar o objeto no 289479d e o card ficava SEM label/estado/custo (ph.agent de uma string
        # = undefined). Issue tem poucos runs → cost_for_execution por run é barato.
        phases: dict[int, dict[str, object]] = {}
        for r in await store.list_runs(tenant, 200, q=issue_id):
            tokens, cost = await store.cost_for_execution(r.id)
            phases[r.id] = {
                "agent": r.agent,
                "state": str(r.state),
                "tokens": tokens,
                "cost_usd": round(cost, 6),
            }
        items = [{**_event_dict(e), "execution_id": e.execution_id} for e in events]
        return JSONResponse({"events": items, "phases": phases})

    async def pr_diff(request: Request) -> JSONResponse:
        # Diff do PR da execução (Fatia 4) — cacheado no banco pelo ciclo de review; a UI só lê.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        pr = await store.get_execution_pr(run.id)
        if pr is None:
            return JSONResponse({"number": None, "url": None, "diff": ""})
        return JSONResponse({"number": pr.number, "url": pr.url, "diff": pr.diff})

    async def list_issues(request: Request) -> JSONResponse:
        # Issues abertas do repo — entry point do refino no cockpit (Fatia 6).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        if issues is None or not repo:
            return JSONResponse({"repo": repo, "issues": [], "note": "GitHub não configurado"})
        result = await issues.list_open_issues_full(repo, limit=50)
        if isinstance(result, Err):
            return JSONResponse({"repo": repo, "issues": [], "error": result.error.message})
        return JSONResponse(
            {
                "repo": repo,
                "issues": [
                    {"number": it.id.number, "title": it.title, "labels": it.labels}
                    for it in result.value
                ],
            }
        )

    async def issue_titles(request: Request) -> JSONResponse:
        # Títulos por número (p/ a Frota): o /issues/tree só traz issues ABERTAS, então a conversa
        # de um run de issue FECHADA mostrava "#N" cru. Best-effort via get_issue (serve fechadas).
        # Cap de 40/chamada (cada nº é 1 round-trip ao GitHub); a UI cacheia e só pede os faltantes.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        nums = [
            int(p) for p in request.query_params.get("nums", "").split(",") if p.strip().isdigit()
        ][:40]
        titles: dict[int, str] = {}
        if issues is not None and repo:
            for n in nums:
                got = await issues.get_issue(IssueId.github(repo, n))
                if isinstance(got, Ok):
                    titles[n] = got.value.title
        return JSONResponse({"titles": titles})

    async def issues_tree(request: Request) -> JSONResponse:
        # Mapa de issues (árvore/DAG): cruza as NOSSAS deps (corpo: "Parte do épico #N" / "Depende
        # de #N") com as NATIVAS do GitHub (sub-issues/tracked/xref via GraphQL). Determinístico;
        # as nossas deps são a fonte primária, as nativas degradam gracioso se a API recusar.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        if issues is None or not repo:
            return JSONResponse(
                {"repo": repo, "nodes": [], "edges": [], "has_cycle": False,
                 "note": "GitHub não configurado"}
            )
        # SNAPSHOT (#389): lê o cache (que o tick de fundo mantém fresco). Vazio (boot) → computa
        # UMA vez sob demanda e popula. A parte CARA (grafo do GitHub) é cacheada; driver = fresco.
        cache = tree_cache()
        graph_part = cache.get(repo)
        if graph_part is None:
            graph_part = await compute_tree_payload(issues, repo, limit=100)
            cache.set(repo, graph_part)
        payload: dict[str, object] = {**graph_part}  # cópia: não muta o snapshot ao anexar o driver
        # driver no mapa (pedido do dono): autonomia (liga/desliga o auto-advance) + issues com run
        # ATIVO agora → o front acende o ▶ driver no épico que está sendo avançado.
        _active = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
        _runs = await store.list_runs(tenant, 300)
        payload["driver"] = {
            "autonomy": os.environ.get("ROBOTO_AUTONOMY", "free"),
            "active_issues": sorted(
                {int(r.issue_id) for r in _runs
                 if r.repo == repo and r.issue_id.isdigit() and r.state in _active}
            ),
        }
        return JSONResponse(payload)

    async def issue_detail(request: Request) -> JSONResponse:
        # Corpo da issue + check de DoR (determinístico, sem LLM) — base do refino (Fatia 6).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if issues is None or not repo:
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        got = await issues.get_issue(IssueId.github(repo, number))
        if isinstance(got, Err):
            return JSONResponse({"error": got.error.message}, status_code=502)
        title, body = got.value.title, got.value.body
        v = check_issue_readiness(IssueDraft(title=title, body=body))
        return JSONResponse(
            {
                "number": number,
                "title": title,
                "body": body,
                "dor": {"ready": v.ready, "missing": v.missing},
            }
        )

    async def issue_readiness(request: Request) -> JSONResponse:
        # Balcão guiado de DoR (#455): veredito DETERMINÍSTICO de prontidão p/ o front gatear o
        # Implementar sem adivinhar. Sem LLM: reusa `check_issue_readiness` (mesma base do
        # `issue_detail`), os bloqueadores por label (#1046, gate do implementar) e detecta se há
        # uma proposta de refino COMPLETA aguardando o OK do humano (D30).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if issues is None or not repo:
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        got = await issues.get_issue(IssueId.github(repo, number))
        if isinstance(got, Err):
            return JSONResponse({"error": got.error.message}, status_code=502)
        title, body = got.value.title, got.value.body
        v = check_issue_readiness(IssueDraft(title=title, body=body))
        # right-sizing (#239/#455): esta issue PARECE épico (várias entregas)? Determinístico (sem
        # LLM — barato p/ poll) → o DorGate surfa "parece épico, considere destrinchar" ANTES de
        # refinar/implementar como UMA issue só. Só avisa, nunca bloqueia.
        epic_hint = is_epic(title, body)
        # blockers: MESMO gate por label que barra o implementar (`status:blocked` etc., #1046).
        blockers: list[dict[str, str]] = []
        labs = await issues.get_issue_labels(IssueId.github(repo, number))
        if isinstance(labs, Ok):
            for bl in blocking_labels(labs.value):
                blockers.append({"label": bl, "detail": "issue marcada como bloqueada"})
        # proposta pendente: refino COMPLETO (DONE) desta issue cujo corpo proposto ainda difere do
        # corpo atual (≠ já aplicado). Pega o run de refine mais RECENTE com proposta não-vazia.
        has_pending = False
        pending_id: int | None = None
        # auto_applied (#455): o refino mais recente APLICOU o DoR sozinho (autonomia free)? → o
        # DorGate mostra "aprovado AUTOMATICAMENTE pelo sistema" (não um ✓ genérico tipo manual).
        auto_applied = False
        current = body.strip()
        for r in sorted(
            await store.list_runs(tenant, 200), key=lambda x: x.id, reverse=True
        ):
            if (
                r.agent == "refine"
                and r.repo == repo
                and r.issue_id == str(number)
                and r.state is RunState.DONE
            ):
                events = await store.session_events(r.id, 0, 500)
                msgs = [e.text for e in events if e.kind == "message" and e.text.strip()]
                auto_applied = any("aplicado automaticamente" in m for m in msgs)
                proposed = _extract_proposal(msgs).strip()
                if proposed and proposed != current:
                    has_pending = True
                    pending_id = r.id
                break  # só o refino mais recente importa (o front re-checa após aplicar)
        return JSONResponse(
            {
                "ready": v.ready,
                "missing": v.missing,
                "blockers": blockers,
                "has_pending_proposal": has_pending,
                "pending_execution_id": pending_id,
                "epic_hint": epic_hint,
                "auto_applied": auto_applied,
            }
        )

    async def issue_refine(request: Request) -> JSONResponse:
        # Conversa de refino (refiner/OpenRouter): transcript -> pergunta OU rascunho (Fatia 6).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if gateway is None:
            return JSONResponse({"error": "modelo não configurado"}, status_code=409)
        payload = await request.json()
        raw = payload.get("transcript", []) if isinstance(payload, dict) else []
        transcript = [
            (str(t[0]), str(t[1])) for t in raw if isinstance(t, list) and len(t) == 2
        ]
        step = await converse(transcript, gateway)
        if isinstance(step, Err):
            return JSONResponse({"error": step.error.message}, status_code=502)
        s = step.value
        if s.draft is not None:
            v = check_issue_readiness(s.draft)
            return JSONResponse(
                {
                    "question": None,
                    "draft": {"title": s.draft.title, "body": s.draft.body},
                    "dor": {"ready": v.ready, "missing": v.missing},
                }
            )
        return JSONResponse({"question": s.question, "draft": None})

    async def refine_with_engine(request: Request) -> JSONResponse:
        # Refino engine-scoped (Fatia 6/C): enfileira run que o motor pega p/ ler o repo e propor.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        if _repo_not_tracked(repo):  # #483: repo fora de config.repos → run órfão + crash
            return JSONResponse(
                {"error": f"repo '{repo}' não está em config.repos (rastreados: "
                          f"{sorted(_allowed_repos)}) — adicione-o antes de despachar"},
                status_code=409,
            )
        # issue de BOT (ex.: Dependency Dashboard do Renovate) não é tarefa — não refina (#455)
        if issues is not None:
            got = await issues.get_issue(IssueId.github(repo, number))
            if isinstance(got, Ok) and is_bot_issue(got.value):
                return JSONResponse(
                    {"error": "issue de bot (ex.: Dependency Dashboard) não é tarefa — ignorada",
                     "author": got.value.author},
                    status_code=409,
                )
        when = datetime.now(UTC)
        ev = GithubEvent(
            tenant=tenant,
            repo=repo,
            issue_id=str(number),
            agent="refine",
            idempotency_key=f"refine:{repo}:{number}:{when.isoformat()}",
        )
        run, _ = await store.insert_run_if_absent(ev, when)
        return JSONResponse({"run_id": run.id})

    async def issue_breakdown_propose(request: Request) -> JSONResponse:
        # Breakdown de épico (#203): PROPÕE sub-issues esqueleto — NÃO cria nada (OK humano vem no
        # /apply). Checa que é épico, semeia a conversa com título+corpo + transcript extra.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if issues is None or gateway is None:
            return JSONResponse({"error": "GitHub/gateway não configurado"}, status_code=409)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        got = await issues.get_issue(IssueId.github(repo, number))
        if isinstance(got, Err):
            return JSONResponse({"error": got.error.message}, status_code=502)
        title, body = got.value.title, got.value.body
        # unifica com o gate de implementar (#294): toda issue barrada como ÉPICO-por-tamanho
        # (oversized) é destrinchável aqui — senão o operador ouve "quebre" e não tem o botão.
        # Spike/definição (entregável único) não conta como oversized (ver check_issue_size).
        single = is_single_deliverable(title, body)
        oversized = check_issue_size(IssueDraft(title=title, body=body), single_deliverable=single)
        if not (is_epic(title, body) or oversized.oversized):
            return JSONResponse(
                {"error": "issue não parece um épico (sem sinais p/ destrinchar)"},
                status_code=409,
            )
        # gate de DECOMPONIBILIDADE (#355): entregável único (spike/definição) é ÁTOMO — NÃO se
        # quebra (foi o que estilhaçou o #486 em 9 issues). Determinístico primeiro; Jev no
        # borderline. Devolve 200 com atom=true (o cockpit explica, não materializa nada).
        atom = await is_decomposable(title, body, decider=decider)
        if not atom.decomposable:
            return JSONResponse({
                "question": None, "items": None, "warnings": [], "atom": True,
                "reason": atom.reason, "source": atom.source,
                "verdict": {
                    "status": "block", "reasons": [f"átomo ({atom.source}): {atom.reason}"],
                },
            })
        payload = await request.json()
        raw = payload.get("transcript", []) if isinstance(payload, dict) else []
        extra = [(str(t[0]), str(t[1])) for t in raw if isinstance(t, list) and len(t) == 2]
        transcript = [("user", f"Épico a destrinchar:\nTítulo: {title}\n\n{body}"), *extra]
        step = await breakdown_converse(transcript, gateway)
        if isinstance(step, Err):
            return JSONResponse({"error": step.error.message}, status_code=502)
        s = step.value
        if s.breakdown is not None:
            # pipeline determinística de right-sizing (ponto único: run_breakdown_pipeline) — tira
            # cerimônia → dobra "Pesquisar X" na impl (🔎) → dobra fases de DoD na entrega (vertical
            # slice) → desfaz cadeia espúria (fan-in).
            pipe = run_breakdown_pipeline(s.breakdown)
            bd = pipe.breakdown
            warnings = review_breakdown(title, body, bd)
            if pipe.folded_dod:
                warnings = [
                    f"fases de DoD dobradas na entrega: {', '.join(pipe.folded_dod)}", *warnings
                ]
            if pipe.folded_research:
                warnings = [
                    f"pesquisa dobrada na impl (🔎): {', '.join(pipe.folded_research)}", *warnings
                ]
            verdict = breakdown_verdict(
                atom=atom, items_left=len(bd.items), removed_ceremony=pipe.removed_ceremony,
                normalized=pipe.normalized, warnings=warnings,
            )
            items = [
                {
                    "title": it.title,
                    "points": it.points,
                    "depends_on_prev": it.depends_on_prev,
                    "depends_on_index": it.depends_on_index,
                    "depends_on_indices": list(it.depends_on_indices),
                }
                for it in bd.items
            ]
            return JSONResponse({
                "question": None, "items": items, "warnings": warnings,
                "verdict": {"status": verdict.status, "reasons": verdict.reasons},
            })
        return JSONResponse({"question": s.question, "items": None, "warnings": []})

    async def issue_breakdown_apply(request: Request) -> JSONResponse:
        # Breakdown de épico (#203): MATERIALIZA os itens confirmados/editados pelo humano — cria as
        # sub-issues encadeadas (Depende de #N) e linka no épico. Só cria o que o painel enviou.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if issues is None:
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        payload = await request.json()
        raw_items = payload.get("items", []) if isinstance(payload, dict) else []
        items: list[SubIssueSkeleton] = []
        for i, it in enumerate(raw_items):
            if not isinstance(it, dict) or not str(it.get("title", "")).strip():
                continue
            pts = [str(p) for p in it.get("points", []) if str(p).strip()]
            # 1º item nunca depende; demais: respeita o flag do painel (default: encadeia)
            dep = bool(it.get("depends_on_prev", True)) and i > 0
            # dependência NOMEADA (DAG): índice 0-based de um item ANTERIOR; vence o encadeamento
            raw_idx = it.get("depends_on_index")
            dep_idx = int(raw_idx) if isinstance(raw_idx, int) and 0 <= raw_idx < i else None
            # FAN-IN (DAG multi-pai): vários índices anteriores (consolidador que espera N frentes)
            raw_multi = it.get("depends_on_indices") or []
            dep_multi = tuple(int(x) for x in raw_multi if isinstance(x, int) and 0 <= x < i)
            items.append(SubIssueSkeleton(str(it["title"]).strip(), pts, dep, dep_idx, dep_multi))
        if not items:
            return JSONResponse({"error": "nenhum item válido para criar"}, status_code=400)
        # gate pré-apply (#359): tira cerimônia defensivamente e RECUSA se não sobrar entregável —
        # o veredito concatena os sinais determinísticos e volta pro cockpit.
        bd, removed = strip_ceremony(Breakdown(items=items))
        verdict = breakdown_verdict(
            atom=None, items_left=len(bd.items), removed_ceremony=removed,
            normalized=False, warnings=[],
        )
        if verdict.status == "block":
            return JSONResponse(
                {"error": "; ".join(verdict.reasons), "verdict": {"status": "block",
                 "reasons": verdict.reasons}},
                status_code=422,
            )
        res = await materialize_breakdown(issues, repo, number, bd)
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=502)
        # materializou → o rascunho cumpriu o papel; apaga pra não reabrir uma proposta já criada
        await store.delete_breakdown_draft(tenant, repo, str(number))
        created = [{"number": c.number, "url": c.url, "title": c.title} for c in res.value]
        return JSONResponse({"created": created})

    async def issue_breakdown_draft(request: Request) -> JSONResponse:
        # Rascunho DURÁVEL do breakdown (#203): GET lê, PUT salva, DELETE descarta — persistido no
        # Store (Postgres), então sobrevive a F5 e troca de dispositivo. Um handler por método.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        if request.method == "GET":
            raw = await store.get_breakdown_draft(tenant, repo, str(number))
            return JSONResponse({"items": json.loads(raw) if raw else None})
        if request.method == "DELETE":
            await store.delete_breakdown_draft(tenant, repo, str(number))
            return JSONResponse({"ok": True})
        payload = await request.json()  # PUT
        items = payload.get("items", []) if isinstance(payload, dict) else []
        await store.set_breakdown_draft(
            tenant, repo, str(number), json.dumps(items), datetime.now(UTC)
        )
        return JSONResponse({"ok": True})

    async def list_prs_action(request: Request) -> JSONResponse:
        # PRs ABERTOS do repo → tela 'Revisar PR' (escolher da lista em vez de digitar o nº).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        if issues is None or not repo:
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        res = await issues.list_open_prs_titled(repo)
        if isinstance(res, Err):
            return JSONResponse({"error": str(res.error)}, status_code=502)
        prs = [{"number": n, "title": t, "author": a} for (n, t, a) in res.value]
        return JSONResponse({"repo": repo, "prs": prs})

    async def review_pr_action(request: Request) -> JSONResponse:
        # Revisar QUALQUER PR aberto (do time/bot, não só do fleet) com o revisor deepseek (JUDGE)
        # e postar o parecer como comentário. reviewer≠autor: o autor é o dono real do PR.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if issues is None or gateway is None:
            return JSONResponse({"error": "GitHub/gateway não configurado"}, status_code=409)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        meta = await issues.get_pr(PrId.github(repo, number))
        diff = await issues.get_pr_diff(PrId.github(repo, number))
        if isinstance(meta, Err) or isinstance(diff, Err):
            return JSONResponse({"error": "não achei o PR (nº/repo?)"}, status_code=404)
        title, author = meta.value
        pr = PullRequest(number=number, author=author, title=title, diff=diff.value)
        strategy = os.environ.get("ROBOTO_REVIEW_STRATEGY", "single")
        # VISIBILIDADE (trilha M/O): o review manual vira uma EXECUÇÃO — aparece em Execuções/
        # Monitor, com feed do veredito, custo medido e PR linkado. Antes era síncrono e invisível.
        when = datetime.now(UTC)
        ev = GithubEvent(
            tenant=tenant, repo=repo, issue_id=str(number), agent="review",
            idempotency_key=f"review:{repo}:{number}:{when.isoformat()}",
        )
        run, _ = await store.insert_run_if_absent(ev, when)
        await store.set_state(run.id, RunState.RUNNING, when)
        await store.append_session_event(
            tenant, run.id, "message", when, text=f"🔎 Revisando PR #{number} de {author}…",
            author="system",
        )
        from roboto.app.metering import MeteredGateway

        review_gw = MeteredGateway(gateway, store, tenant=tenant, run_id=run.id, now=when)
        # #151: re-review não repete — passa os comentários anteriores do PR como contexto
        previo = await issues.get_pr_comments(PrId.github(repo, number))
        contexto = previo.value if isinstance(previo, Ok) else None
        res = await revisar_pr(
            pr, review_gw, reviewer="review", contexto_previo=contexto, strategy=strategy
        )
        if isinstance(res, Err):
            await store.append_session_event(
                tenant, run.id, "message", when, text=f"⚠️ review falhou: {res.error.message}"
            )
            await store.set_state(run.id, RunState.FAILED, when)
            return JSONResponse({"error": res.error.message, "run_id": run.id}, status_code=502)
        findings = res.value
        # GATE DE CI (não aprova sobre CI vermelha): o juiz lê o DIFF e é CEGO ao build/teste. Se os
        # checks do PR estão vermelhos, injeta um BLOQUEADOR — passar no LLM não cobre CI quebrado
        # (#333: bump do renovate que quebrou o `verify`, e o review aprovava assim mesmo).
        ci = await issues.check_failures(PrId.github(repo, number))
        if isinstance(ci, Ok) and ci.value.strip():
            from roboto.agents.review import Finding

            findings = [
                Finding(
                    titulo="CI vermelho — checks falhando (resolver antes de aprovar)",
                    severidade="bloqueador", arquivo="-", linha=0, confianca="alta",
                    evidencia=ci.value.strip()[:1000],
                ),
                *findings,
            ]
        # GATE DE CONFLITO: PR que conflita com a base (mergeable_state='dirty') não pode ser
        # aprovado — o diff revisado NÃO reflete o merge (run #368 aprovou o #582 CONFLICTING). O
        # harness injeta o bloqueador (determinístico); resolve-se o conflito e re-revisa.
        from roboto.agents.review import conflict_blocker_finding

        ms = await issues.pr_mergeable_state(PrId.github(repo, number))
        conflito = conflict_blocker_finding(ms.value if isinstance(ms, Ok) else "")
        if conflito is not None:
            findings = [conflito, *findings]
        inline, body, aprovado = montar_review(findings)
        body += f"\n{BOT_MARKER}"
        # tenta INLINE (submit_review); se o GitHub recusar as linhas (fora do diff), cai no resumo
        posted = await issues.submit_review(PrId.github(repo, number), body, inline)
        if isinstance(posted, Err):
            await issues.comment_pr(PrId.github(repo, number), body)
        veredito = "aprovado ✅" if aprovado else "pediu correções 🔁 — " + "; ".join(
            f.titulo for f in findings
        )
        await store.append_session_event(
            tenant, run.id, "message", when, text=f"Veredito do PR #{number}: {veredito}"
        )
        url = pr_url(forge, repo, number, host=forge_host)
        await store.set_execution_pr(run.id, number, url, diff.value, when)
        await store.set_state(run.id, RunState.DONE, when)
        return JSONResponse(
            {
                "approved": aprovado,
                "issues": [f.titulo for f in findings],
                "findings": [
                    {"severidade": f.severidade, "titulo": f.titulo, "arquivo": f.arquivo,
                     "linha": f.linha, "confianca": f.confianca}
                    for f in findings
                ],
                "number": number,
                "author": author,
                "run_id": run.id,
            }
        )

    async def implement_with_engine(request: Request) -> JSONResponse:
        # Executar a issue PELO cockpit: enfileira um run `agent='impl'` que o `process_pr_run_tick`
        # pega p/ codar e abrir PR. Local, a label `roboto` NÃO dispara (é webhook, precisa URL
        # pública); aqui o gatilho é este botão. Gate de DoR (issue-first): só coda issue PRONTA.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        if _repo_not_tracked(repo):  # #483: repo fora de config.repos → run órfão + crash
            return JSONResponse(
                {"error": f"repo '{repo}' não está em config.repos (rastreados: "
                          f"{sorted(_allowed_repos)}) — adicione-o antes de despachar"},
                status_code=409,
            )
        if issues is None:
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        got = await issues.get_issue(IssueId.github(repo, number))
        if isinstance(got, Err):
            return JSONResponse({"error": got.error.message}, status_code=502)
        # issue de BOT (ex.: Dependency Dashboard do Renovate) não é tarefa — não implementa (#455)
        if is_bot_issue(got.value):
            return JSONResponse(
                {"error": "issue de bot (ex.: Dependency Dashboard) não é tarefa — ignorada",
                 "author": got.value.author},
                status_code=409,
            )
        title, body = got.value.title, got.value.body
        # gate anti-codar-definição (#158): não implementa task de DEFINIÇÃO CONFIANTE (done = spec)
        tclass = classificar_task(title, body)
        if tclass.task_type is TaskType.DEFINICAO and tclass.confianca == "alta":
            return JSONResponse(
                {"error": "task de definição não é implementada (done = spec aprovada)",
                 "sinais": tclass.sinais},
                status_code=409,
            )
        verdict = check_issue_readiness(IssueDraft(title=title, body=body))
        if not verdict.ready:
            return JSONResponse(
                {"error": "issue não está pronta (DoR)", "missing": verdict.missing},
                status_code=409,
            )
        # gate de PRONTIDÃO por LABEL (#1046): `status:blocked` = veredito humano/refino de "não
        # pronta" que o DoR estrutural e o parser de `#N` não veem (a #286 dependia de T1/T2 que nem
        # eram issue). Barra no botão, com feedback na hora (o tick é o backstop autoritativo).
        labs = await issues.get_issue_labels(IssueId.github(repo, number))
        if isinstance(labs, Ok) and (bl := blocking_labels(labs.value)):
            return JSONResponse(
                {"error": f"issue não está pronta (bloqueada: {', '.join(bl)})", "labels": bl},
                status_code=409,
            )
        # gate de ÉPICO por LABEL (#455): épico se DESTRINCHA (breakdown), não se implementa — senão
        # o motor abre o run, vê "é épico de rastreio", não edita nada e o run morre (ex.: #75 no
        # #632). É o label `epic` EXPLÍCITO (não a heurística de critérios, que foi revertida).
        if isinstance(labs, Ok) and any((x or "").strip().lower() == "epic" for x in labs.value):
            return JSONResponse(
                {"error": "é um épico — destrinche em sub-issues (não implemente direto)",
                 "epic": True},
                status_code=409,
            )
        # right-sizing NÃO bloqueia o implementar (revertido): contar critério é proxy ruim de épico
        # — feature coesa / análise pode ter 9 critérios (#297). O sinal é advisory no refino
        # (`app/epic_signal` + Jev); o implementar confia que o refino já right-sizou.
        # guard: recusa se já há impl ATIVO pra esta issue (evita duplo-clique / dois runs).
        # "Ativo" = ainda não terminou (queued/running/verifying).
        active_states = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
        for r in await store.list_runs(tenant, 100):
            if (
                r.agent == "impl"
                and r.repo == repo
                and r.issue_id == str(number)
                and r.state in active_states
            ):
                return JSONResponse(
                    {"error": "já existe implementação ativa para esta issue", "run_id": r.id},
                    status_code=409,
                )
        when = datetime.now(UTC)
        ev = GithubEvent(
            tenant=tenant,
            repo=repo,
            issue_id=str(number),
            agent="impl",
            idempotency_key=f"impl:{repo}:{number}:{when.isoformat()}",
        )
        run, _ = await store.insert_run_if_absent(ev, when)
        return JSONResponse({"run_id": run.id})

    async def drive_epic_action(request: Request) -> JSONResponse:
        # DRIVER DE ÉPICO (fatia 3, #322): pega o épico, lê as filhas abertas e DESPACHA as PRONTAS
        # (não-bloqueadas, deps fechadas) sem impl ativo. SUBDIVIDE filha-épico em esqueletos;
        # para de despachar se o GASTO das filhas passou do teto (ROBOTO_EPIC_BUDGET_USD). Não
        # mergeia. Re-rodar pega o resto. Cada despacho passa pela escada worker→gerente→humano.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        epic = int(request.path_params["number"])
        if not repo or issues is None:
            return JSONResponse({"error": "repo/GitHub não configurado"}, status_code=409)
        when = datetime.now(UTC)
        active_states = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
        runs = await store.list_runs(tenant, 300)
        budget_usd = float(os.environ.get("ROBOTO_EPIC_BUDGET_USD", "0") or "0")

        async def _list_full(r: str) -> list[tuple[int, str, str, list[str], str]]:
            # a porta devolve ``Issue`` canônico; o epic_driver/plan_epic consomem a tupla crua
            # (nº, título, corpo, labels, state) — projeta de volta p/ não re-threadar aquele lado.
            res = await issues.list_open_issues_full(r, limit=100)
            if not isinstance(res, Ok):
                return []
            return [
                (it.id.number, it.title, it.body, it.labels, it.state)
                for it in res.value
                if not is_bot_issue(it)  # bot (Dependency Dashboard) nunca entra no driver (#455)
            ]

        async def _is_active(n: int) -> bool:
            # "não despachar": impl/refine RODANDO (refine conta — não enfileira refine em cima de
            # refine) OU um impl que já CONCLUIU (DONE) — impl DONE = issue já implementada/no-op
            # deliberado; re-despachar gera loop. Refine DONE não bloqueia (segue pro impl). (#455)
            for x in runs:
                if x.repo != repo or x.issue_id != str(n):
                    continue
                if x.agent in ("impl", "refine") and x.state in active_states:
                    return True
                if x.agent == "impl" and x.state is RunState.DONE:
                    return True
            return False

        async def _dispatch(n: int) -> bool:
            # roteia por DoR: esqueleto de breakdown (DoR incompleto: sem Contexto/Escopo/Critérios/
            # DoD) vai pra REFINE primeiro; só a issue PRONTA vai pra impl. Sem isto o driver manda
            # o esqueleto pro impl, o gate recusa e a cadeia do épico TRAVA no 1º esqueleto.
            agent = "impl"
            got = await issues.get_issue(IssueId.github(repo, n))
            if isinstance(got, Ok):
                title, body = got.value.title, got.value.body
                if not check_issue_readiness(IssueDraft(title=title, body=body)).ready:
                    agent = "refine"
            ev = GithubEvent(
                tenant=tenant, repo=repo, issue_id=str(n), agent=agent,
                idempotency_key=f"{agent}:{repo}:{n}:{when.isoformat()}",
            )
            await store.insert_run_if_absent(ev, when)
            return True

        async def _spend_for(nums: list[int]) -> float:
            # gasto do épico = soma do custo dos runs das filhas (US$)
            alvo = {str(n) for n in nums}
            total = 0.0
            for x in runs:
                if x.issue_id in alvo:
                    _tok, cost = await store.cost_for_execution(x.id)
                    total += cost
            return total

        async def _subdivide(n: int) -> list[int]:
            # filha-épico → breakdown (agêntico) materializa sub-issues esqueleto (precisam refino)
            if gateway is None:
                return []
            got = await issues.get_issue(IssueId.github(repo, n))
            if not isinstance(got, Ok):
                return []
            ititle, ibody = got.value.title, got.value.body
            step = await breakdown_converse(
                [("user", f"Épico a destrinchar:\nTítulo: {ititle}\n\n{ibody}")], gateway,
            )
            if not isinstance(step, Ok) or step.value.breakdown is None:
                return []
            # right-sizing: dobra fases de DoD/pesquisa/cerimônia ANTES de criar (o ▶ materializava
            # o breakdown CRU, gerando a cadeia super-granular #508→#513). Ponto único de verdade.
            sized = run_breakdown_pipeline(step.value.breakdown).breakdown
            applied = await materialize_breakdown(issues, repo, n, sized)
            return [c.number for c in applied.value] if isinstance(applied, Ok) else []

        # AUTO-BREAKDOWN do épico-RAIZ (▶ cria as issues): épico sem filhas → destrincha ELE MESMO
        # antes de drivar (senão o ▶ num épico cru não tinha o que despachar). Só no ▶ MANUAL (1
        # épico) — NUNCA no tick autônomo (destrincharia TODOS de uma vez). Idempotente: só total=0.
        # Se o breakdown pedir pergunta (épico raso), volta [] (sem efeito).
        raiz_subdividida: list[int] = []
        _plan0 = plan_epic(epic, await _list_full(repo))
        if _plan0.total == 0:
            raiz_subdividida = await _subdivide(epic)

        res = await drive_epic(
            repo=repo, epic=epic, list_full=_list_full, is_active=_is_active,
            dispatch=_dispatch, wip_limit=wip_limit, budget_usd=budget_usd,
            spend_for=_spend_for, subdivide=_subdivide,
        )
        return JSONResponse({
            "epic": epic, "total": res.plan.total, "ready": res.plan.ready,
            "waiting": res.plan.waiting, "to_subdivide": res.plan.to_subdivide,
            "dispatched": res.dispatched, "subdivided": res.subdivided,
            "epic_subdividido": raiz_subdividida,  # sub-issues criadas destrinchando o épico-raiz
            "spent_usd": round(res.spent_usd, 4), "budget_usd": res.budget_usd,
            "budget_blocked": res.budget_blocked,
        })

    async def issue_resolve_action(request: Request) -> JSONResponse:
        # RESOLUÇÃO conversacional de uma needs-human (trilha O): abre uma SESSÃO VIVA do motor
        # (agent='resolve', persona de PARCEIRO) ancorada na issue p/ o humano RESOLVER conversando.
        # NÃO é harness, é problem-solving com o motor. O cockpit abre o Chat nesse run.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        if start_session is None:
            return JSONResponse(
                {"error": "sessão viva indisponível (sem motor claude_code)"}, status_code=409
            )
        when = datetime.now(UTC)
        ev = GithubEvent(
            tenant=tenant, repo=repo, issue_id=str(number), agent="resolve",
            idempotency_key=f"resolve:{repo}:{number}:{when.isoformat()}",
        )
        run, _ = await store.insert_run_if_absent(ev, when)
        await start_session(
            run,
            "Vamos resolver esta issue juntos. O fleet não conseguiu verificar — me ajude a "
            "entender as opções (device farm, QA manual, mock, adiar), decidir e registrar.",
        )
        return JSONResponse({"run_id": run.id})

    async def correct_pr_action(request: Request) -> JSONResponse:
        # B: corrigir um PR JÁ ABERTO conforme o review. Enfileira um run `agent='correct'` que o
        # `process_correct_tick` pega (checkout da branch do PR → review → corrige → force-push →
        # re-review). `issue_id` carrega o NÚMERO do PR.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        repo = request.query_params.get("repo") or default_repo
        number = int(request.path_params["number"])
        if not repo:
            return JSONResponse({"error": "repo não configurado"}, status_code=409)
        active_states = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
        for r in await store.list_runs(tenant, 100):
            if (
                r.agent == "correct"
                and r.repo == repo
                and r.issue_id == str(number)
                and r.state in active_states
            ):
                return JSONResponse(
                    {"error": "já existe correção ativa para este PR", "run_id": r.id},
                    status_code=409,
                )
        when = datetime.now(UTC)
        # prefixo `human-correct`: disparo EXPLÍCITO do operador → process_correct_tick ignora o cap
        # de tentativas (o cap é anti-spam do POLLER; o humano re-disparando É a "decisão humana" a
        # que o próprio bound defere). (#455)
        ev = GithubEvent(
            tenant=tenant,
            repo=repo,
            issue_id=str(number),
            agent="correct",
            idempotency_key=f"human-correct:{repo}:{number}:{when.isoformat()}",
        )
        run, _ = await store.insert_run_if_absent(ev, when)
        return JSONResponse({"run_id": run.id})

    async def proposal(request: Request) -> JSONResponse:
        # Último texto do motor nesta execução = o rascunho proposto (pré-preenche o "aplicar").
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        events = await store.session_events(run.id, 0, 500)
        msgs = [e.text for e in events if e.kind == "message" and e.text.strip()]
        body = _extract_proposal(msgs)
        return JSONResponse({"body": body, "issue_id": run.issue_id})

    async def apply_proposal(request: Request) -> JSONResponse:
        # Aplica o corpo (editado pelo humano) na issue do GitHub + comentário de trilha (D30).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        run = await _owned_run(request)
        if run is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        if issues is None or not run.issue_id.isdigit():
            return JSONResponse({"error": "GitHub não configurado"}, status_code=409)
        payload = await request.json()
        body = str(payload.get("body", "")).strip() if isinstance(payload, dict) else ""
        if not body:
            return JSONResponse({"error": "body vazio"}, status_code=400)
        number = int(run.issue_id)
        got = await issues.get_issue(IssueId.github(run.repo, number))
        title = got.value.title if isinstance(got, Ok) else f"#{number}"
        res = await issues.update_issue(
            IssueId.github(run.repo, number), title=title, body=body
        )
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=502)
        # trilha de refino: comenta na ISSUE (comment canônico), não no PR.
        await issues.comment(
            IssueId.github(run.repo, number), "📝 Issue refinada pelo fleet (via cockpit)."
        )
        return JSONResponse({"ok": True, "number": number})

    async def models_list(request: Request) -> JSONResponse:
        # switcher (trilha I): modelos por etapa — override salvo + efetivo + se aplica ao vivo.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_models is None:
            return JSONResponse({"error": "switcher indisponível (sem motor)"}, status_code=409)
        return JSONResponse({"stages": live_models.snapshot()})

    async def models_update(request: Request) -> JSONResponse:
        # troca SEM restart: persiste no app_config e aplica no gateway/motores em memória.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_models is None:
            return JSONResponse({"error": "switcher indisponível (sem motor)"}, status_code=409)
        payload = await request.json()
        raw = payload.get("updates", payload) if isinstance(payload, dict) else {}
        updates = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        # card à prova de erro (#455): valida ANTES de aplicar — um modelo de motor com prefixo que
        # não resolve numa conta de motor (ou vazio após a vírgula) iria pro gateway em silêncio.
        erro = live_models.validate(updates)
        if erro is not None:
            return JSONResponse({"error": erro}, status_code=400)
        stages = await live_models.set_models(updates)
        return JSONResponse({"stages": stages})

    async def accounts_list(request: Request) -> JSONResponse:
        # contas de provedor (multi-provedor, trilha O) — forma pública, sem segredo.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_accounts is None:
            return JSONResponse({"error": "contas indisponíveis"}, status_code=409)
        return JSONResponse({"accounts": live_accounts.snapshot()})

    # Catálogo de modelos AO VIVO por provedor (trilha O): a tela sugere a lista REAL que cada
    # provedor publica (OpenRouter é a grande, pública). Cache em memória por slug com TTL — não
    # martela os endpoints a cada abertura da tela. OpenRouter busca sempre (público); Anthropic/
    # OpenAI só com conta de API key (x-api-key / Bearer). Best-effort: provedor que falha vira [].
    _CATALOG_TTL_SECONDS = 3600.0
    _catalog_cache: dict[str, tuple[float, list[str]]] = {}  # slug → (buscado_em_mono, modelos)

    def _catalog_getter() -> HttpGetter:
        if model_catalog_get is not None:
            return model_catalog_get

        async def _httpx_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
            import httpx  # import tardio: só runtime toca a rede

            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(url, headers=headers)
                try:
                    body = resp.json()
                except ValueError:
                    body = {}
                return resp.status_code, body if isinstance(body, dict) else {}

        return _httpx_get

    def _provider_api_key(slug: str) -> str | None:
        """Chave bruta p/ montar a auth do catálogo deste provedor (NUNCA logada/ecoada). Retorna
        None quando o provedor exige chave e não há conta de API key habilitada; "" p/ OpenRouter
        sem chave (busca pública assim mesmo)."""
        if live_accounts is None:
            return None
        found_enabled_openrouter = False
        for public in live_accounts.snapshot():
            kind = str(public.get("kind", ""))
            account_slug = (
                "anthropic" if kind.startswith("anthropic")
                else "openai" if kind.startswith("openai")
                else "openrouter"
            )
            if account_slug != slug or public.get("blocked"):
                continue
            account = live_accounts.get(str(public.get("id", "")))
            if account is None:
                continue
            if slug == "openrouter":
                if account.api_key:
                    return account.api_key  # chave da conta OpenRouter (Bearer opcional)
                found_enabled_openrouter = True
            elif account.api_key:
                return account.api_key  # Anthropic/OpenAI: só conta de API key (x-api-key/Bearer)
        return "" if (slug == "openrouter" and found_enabled_openrouter) else None

    async def models_catalog(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_accounts is None:
            return JSONResponse({"catalog": {}})
        get = _catalog_getter()
        now_mono = time.monotonic()
        catalog: dict[str, list[str]] = {}
        # OpenRouter sempre (público); Anthropic/OpenAI só se houver conta de API key.
        for slug in ("openrouter", "anthropic", "openai"):
            api_key = _provider_api_key(slug)
            if api_key is None:
                continue  # provedor sem conta elegível → mantém a lista curada do front
            cached = _catalog_cache.get(slug)
            if cached is not None and now_mono - cached[0] < _CATALOG_TTL_SECONDS:
                models = cached[1]
            else:
                models = await fetch_models(slug, get=get, api_key=api_key)
                if models:  # só cacheia sucesso — um tropeço não "congela" vazio por 1h
                    _catalog_cache[slug] = (now_mono, models)
            if models:
                catalog[slug] = models
        return JSONResponse({"catalog": catalog})

    async def accounts_save(request: Request) -> JSONResponse:
        # cria/atualiza conta; segredo ausente preserva o atual (a UI manda redacted). Hot-reload.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_accounts is None:
            return JSONResponse({"error": "contas indisponíveis"}, status_code=409)
        payload = await request.json()
        spec = {str(k): str(v) for k, v in payload.items()} if isinstance(payload, dict) else {}
        res = await live_accounts.save(spec)
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=400)
        return JSONResponse({"accounts": res.value})

    async def accounts_delete(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_accounts is None:
            return JSONResponse({"error": "contas indisponíveis"}, status_code=409)
        res = await live_accounts.delete(request.path_params["account_id"])
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=400)
        return JSONResponse({"accounts": res.value})

    # allowlist do secret-scan (H, #455): o humano marca valores/arquivos PÚBLICOS (ex.: Firebase
    # Web key) como seguros — o scan passa a ignorá-los. Determinístico, nada de LLM. O valor NUNCA
    # é ecoado inteiro (snapshot já o traz redigido). Mesmo padrão de auth/409 das rotas /accounts.
    async def secret_allowlist_list(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_secret_allowlist is None:
            return JSONResponse({"error": "allowlist indisponível (sem motor)"}, status_code=409)
        return JSONResponse({"allowlist": live_secret_allowlist.snapshot()})

    async def secret_allowlist_add(request: Request) -> JSONResponse:
        # adiciona entrada {value?, path?, note}; 400 se não vier value nem path (liberaria tudo)
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_secret_allowlist is None:
            return JSONResponse({"error": "allowlist indisponível (sem motor)"}, status_code=409)
        payload = await request.json()
        spec = {str(k): str(v) for k, v in payload.items()} if isinstance(payload, dict) else {}
        res = await live_secret_allowlist.add(spec)
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=400)
        return JSONResponse({"allowlist": res.value})

    async def secret_allowlist_delete(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_secret_allowlist is None:
            return JSONResponse({"error": "allowlist indisponível (sem motor)"}, status_code=409)
        res = await live_secret_allowlist.remove(request.path_params["entry_id"])
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=400)
        return JSONResponse({"allowlist": res.value})

    # Login de assinatura Claude (trilha O): fluxo OAuth 2.0 PKCE DIRETO (sem o binário `claude`,
    # sem screen-scraping). `start()` devolve o LINK de autorização; o humano autoriza e cola o
    # CÓDIGO; `submit()` troca por token e salvamos como conta anthropic_subscription. Funciona
    # inclusive na imagem cockpit-only (não precisa do motor).
    claude_login = ClaudeLogin()

    async def oauth_start(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        res = await claude_login.start()
        if isinstance(res, Err):
            return JSONResponse({"error": res.error.message}, status_code=409)
        return JSONResponse(res.value)  # {login_id, url}

    async def oauth_submit(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if live_accounts is None:
            return JSONResponse({"error": "contas indisponíveis"}, status_code=409)
        payload = await request.json()
        data = {str(k): str(v) for k, v in payload.items()} if isinstance(payload, dict) else {}
        tok = await claude_login.submit(data.get("login_id", ""), data.get("code", ""))
        if isinstance(tok, Err):
            # 429 (rate-limit da Anthropic) é transitório e não consumiu o código: status próprio
            # p/ a UI mostrar "aguarde o cooldown", não "código inválido" (#455 — nada silencioso).
            code = 429 if tok.error.kind == "rate_limit" else 400
            return JSONResponse(
                {"error": tok.error.message, "kind": tok.error.kind}, status_code=code
            )
        # grava o trio colhido como conta de assinatura (anthropic_subscription): access +
        # refresh_token + expires. Sem o refresh_token o auto-refresh não teria com o que renovar e
        # o access venceria (~8h) → 401 "OAuth access token has expired" → motor morto (#455).
        saved = await live_accounts.save({
            "id": data.get("id", "max"),
            "kind": "anthropic_subscription",
            "label": data.get("label", "Claude (assinatura)"),
            "oauth_token": tok.value.access,
            "refresh_token": tok.value.refresh,
            "expires_at_ms": str(tok.value.expires_at_ms),
        })
        if isinstance(saved, Err):
            return JSONResponse({"error": saved.error.message}, status_code=400)
        return JSONResponse({"accounts": saved.value})

    async def dead_letter_list(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        items = await store.list_dead_letter(tenant)
        return JSONResponse({
            "dead_letter": [
                {"id": d.id, "source": d.source, "ref_id": d.ref_id, "kind": d.kind,
                 "error": d.error, "attempts": d.attempts, "created_at": d.created_at.isoformat()}
                for d in items
            ]
        })

    async def dead_letter_replay(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        ok = await store.replay_dead_letter(int(request.path_params["dl_id"]), datetime.now(UTC))
        if not ok:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse({"ok": True})

    # limiares do agente de higiene (#472): disco/cache/worktree/intervalo. O GET lê o os.environ
    # (fonte viva; semeado pelo app_config no boot). O PUT persiste no app_config + aplica no env
    # → vale no PRÓXIMO tick periódico sem reiniciar o daemon.
    _HYGIENE_DEFAULTS = {
        "ROBOTO_DISK_GC_PCT": "85.0",
        "ROBOTO_BUILD_CACHE_CAP_GB": "20.0",
        "ROBOTO_WORKTREE_MAX_AGE_DAYS": "7",
        "ROBOTO_HYGIENE_INTERVAL_S": "1800",
    }

    def _hygiene_state() -> dict[str, object]:
        return {
            "disk_gc_pct": float(os.environ.get("ROBOTO_DISK_GC_PCT", "85.0") or "85.0"),
            "build_cache_cap_gb": float(
                os.environ.get("ROBOTO_BUILD_CACHE_CAP_GB", "20.0") or "20.0"
            ),
            "worktree_max_age_days": int(
                os.environ.get("ROBOTO_WORKTREE_MAX_AGE_DAYS", "7") or "7"
            ),
            "hygiene_interval_s": int(
                os.environ.get("ROBOTO_HYGIENE_INTERVAL_S", "1800") or "1800"
            ),
        }

    async def hygiene_get(request: Request) -> JSONResponse:
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(_hygiene_state())

    async def hygiene_set(request: Request) -> JSONResponse:
        # Persiste no app_config + aplica no os.environ — vale no PRÓXIMO tick (sem restart).
        # O intervalo do `run_periodic` foi fixado no boot; muda o limiar/capping em tempo real.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        updates: dict[str, str] = {}
        if "disk_gc_pct" in payload:
            try:
                v = float(payload["disk_gc_pct"])
            except (TypeError, ValueError):
                return JSONResponse(
                    {"error": f"disk_gc_pct inválido: {payload['disk_gc_pct']!r}"},
                    status_code=400,
                )
            if not (50.0 <= v <= 99.0):
                return JSONResponse(
                    {"error": f"disk_gc_pct fora do intervalo [50, 99]: {v}"},
                    status_code=400,
                )
            updates["ROBOTO_DISK_GC_PCT"] = str(v)
        if "build_cache_cap_gb" in payload:
            try:
                v = float(payload["build_cache_cap_gb"])
            except (TypeError, ValueError):
                return JSONResponse(
                    {"error": f"build_cache_cap_gb inválido: {payload['build_cache_cap_gb']!r}"},
                    status_code=400,
                )
            if v < 1.0:
                return JSONResponse(
                    {"error": f"build_cache_cap_gb mínimo é 1 GB: {v}"},
                    status_code=400,
                )
            updates["ROBOTO_BUILD_CACHE_CAP_GB"] = str(v)
        if "worktree_max_age_days" in payload:
            try:
                v_int = int(payload["worktree_max_age_days"])
            except (TypeError, ValueError):
                return JSONResponse(
                    {
                        "error": (
                            f"worktree_max_age_days inválido: "
                            f"{payload['worktree_max_age_days']!r}"
                        )
                    },
                    status_code=400,
                )
            if v_int < 1:
                return JSONResponse(
                    {"error": f"worktree_max_age_days mínimo é 1 dia: {v_int}"},
                    status_code=400,
                )
            updates["ROBOTO_WORKTREE_MAX_AGE_DAYS"] = str(v_int)
        if "hygiene_interval_s" in payload:
            try:
                v_int = int(payload["hygiene_interval_s"])
            except (TypeError, ValueError):
                return JSONResponse(
                    {
                        "error": (
                            f"hygiene_interval_s inválido: {payload['hygiene_interval_s']!r}"
                        )
                    },
                    status_code=400,
                )
            if v_int < 60:
                return JSONResponse(
                    {"error": f"hygiene_interval_s mínimo é 60 s: {v_int}"},
                    status_code=400,
                )
            updates["ROBOTO_HYGIENE_INTERVAL_S"] = str(v_int)
        if not updates:
            return JSONResponse({"error": "nenhum campo reconhecido"}, status_code=400)
        for env_key, val in updates.items():
            os.environ[env_key] = val
        await store.set_app_config(updates, datetime.now(UTC))
        return JSONResponse(_hygiene_state())

    async def _load_json_config(key: str) -> object:
        raw = (await store.get_app_config()).get(key, "")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    async def update_get(request: Request) -> JSONResponse:
        # auto-update (#501): versão atual + a proposta detectada pelo tick (ou null) + o estado de
        # aprovação. NÃO aplica nada — só expõe p/ o cockpit. O swap é a #502.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from roboto import __version__

        return JSONResponse(
            {
                "current_version": __version__,
                "channel": os.environ.get("ROBOTO_RELEASE_CHANNEL", "stable"),
                # NUNCA ecoa o segredo — só se há token configurado (p/ o cockpit mostrar estado).
                "pull_token_set": bool(os.environ.get("GHCR_PULL_TOKEN", "")),
                "proposal": await _load_json_config("UPDATE_PROPOSAL"),
                "approved": await _load_json_config("UPDATE_APPROVED"),
            }
        )

    async def update_set(request: Request) -> JSONResponse:
        # auto-update (#501): edita o canal e o token de pull do GHCR (segredo, cifrado via
        # secretbox pois GHCR_PULL_TOKEN ∈ SECRET_KEYS). Vale no próximo tick/pull (sem restart).
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        updates: dict[str, str] = {}
        if "channel" in payload:
            canal = str(payload["channel"])
            if canal not in ("stable", "beta", "dogfood"):
                return JSONResponse({"error": f"channel inválido: {canal!r}"}, status_code=400)
            updates["ROBOTO_RELEASE_CHANNEL"] = canal
        if "ghcr_pull_token" in payload:  # "" limpa o token; valor novo troca (ex.: expirou)
            updates["GHCR_PULL_TOKEN"] = str(payload["ghcr_pull_token"])
        if not updates:
            return JSONResponse({"error": "nenhum campo reconhecido"}, status_code=400)
        for env_key, val in updates.items():
            os.environ[env_key] = val
        await store.set_app_config(updates, datetime.now(UTC))
        return JSONResponse(
            {
                "channel": os.environ.get("ROBOTO_RELEASE_CHANNEL", "stable"),
                "pull_token_set": bool(os.environ.get("GHCR_PULL_TOKEN", "")),
            }
        )

    async def update_approve(request: Request) -> JSONResponse:
        # aprovação HUMANA (#501): registra UPDATE_APPROVED p/ o updater-sidecar (#502) consumir e
        # fazer o swap. Exige proposta ativa; se o corpo trouxer `version`, tem que bater com ela.
        if _unauthorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload inválido"}, status_code=400)
        proposta = await _load_json_config("UPDATE_PROPOSAL")
        if not isinstance(proposta, dict):
            return JSONResponse({"error": "sem proposta de update ativa"}, status_code=409)
        pedida = str(payload.get("version", ""))
        if pedida and pedida != proposta.get("version"):
            msg = f"versão {pedida!r} ≠ proposta {proposta.get('version')!r}"
            return JSONResponse({"error": msg}, status_code=409)
        registro = {
            "version": proposta.get("version"),
            "image_digest": proposta.get("image_digest"),
            "rollback_safe": proposta.get("rollback_safe", True),  # #502: honra expand/contract
            "migrations": proposta.get("migrations", []),
            "at": datetime.now(UTC).isoformat(),
        }
        await store.set_app_config({"UPDATE_APPROVED": json.dumps(registro)}, datetime.now(UTC))
        return JSONResponse({"approved": registro})

    return [
        *shell_routes(),
        Route("/healthz", healthz),
        Route("/dead-letter", dead_letter_list),
        Route("/dead-letter/{dl_id:int}/replay", dead_letter_replay, methods=["POST"]),
        Route("/executions", list_executions),
        Route("/executions/{run_id:int}", execution_detail),
        Route("/executions/{run_id:int}/cancel", cancel, methods=["POST"]),
        Route("/executions/{run_id:int}/retry", retry, methods=["POST"]),
        Route(
            "/executions/{run_id:int}/allow-secret",
            allow_secret_action,
            methods=["POST"],
        ),
        Route("/executions/{run_id:int}/revert", revert, methods=["POST"]),
        Route("/executions/{run_id:int}/terminal", terminal),
        Route("/executions/{run_id:int}/events", events_stream),
        Route("/executions/{run_id:int}/diff", pr_diff),
        Route("/executions/{run_id:int}/message", steer_message, methods=["POST"]),
        Route("/executions/{run_id:int}/interrupt", interrupt_session, methods=["POST"]),
        Route("/executions/{run_id:int}/end", end_session, methods=["POST"]),
        Route("/issues", list_issues),
        Route("/issues/tree", issues_tree),
        Route("/issues/titles", issue_titles),
        Route("/issues/{number:int}", issue_detail),
        Route("/issues/{number:int}/readiness", issue_readiness),
        Route("/issues/{number:int}/events", issue_events),
        Route("/issues/{number:int}/refine", issue_refine, methods=["POST"]),
        Route("/issues/{number:int}/refine-engine", refine_with_engine, methods=["POST"]),
        Route("/issues/{number:int}/implement", implement_with_engine, methods=["POST"]),
        Route("/epics/{number:int}/drive", drive_epic_action, methods=["POST"]),
        Route("/issues/{number:int}/resolve", issue_resolve_action, methods=["POST"]),
        Route("/issues/{number:int}/breakdown", issue_breakdown_propose, methods=["POST"]),
        Route("/issues/{number:int}/breakdown/apply", issue_breakdown_apply, methods=["POST"]),
        Route(
            "/issues/{number:int}/breakdown/draft",
            issue_breakdown_draft,
            methods=["GET", "PUT", "DELETE"],
        ),
        Route("/prs", list_prs_action, methods=["GET"]),
        Route("/prs/{number:int}/review", review_pr_action, methods=["POST"]),
        Route("/prs/{number:int}/correct", correct_pr_action, methods=["POST"]),
        Route("/executions/{run_id:int}/proposal", proposal),
        Route("/executions/{run_id:int}/apply", apply_proposal, methods=["POST"]),
        Route("/interactions", pending_interactions),
        Route("/interactions/{interaction_id:int}/answer", answer_interaction, methods=["POST"]),
        Route("/costs", costs),
        Route("/overview", overview),
        Route("/env", env_metrics),
        Route("/models", models_list),
        Route("/models", models_update, methods=["PUT"]),
        Route("/autonomy", autonomy_set, methods=["PUT"]),
        Route("/wip", wip_get),
        Route("/wip", wip_set, methods=["POST"]),
        Route("/flags", flags_get),
        Route("/flags", flags_set, methods=["PUT"]),
        Route("/engine", engine_get),
        Route("/engine", engine_set, methods=["PUT"]),
        Route("/restart", restart, methods=["POST"]),
        Route("/issue-provider", issue_provider_get),
        Route("/issue-provider", issue_provider_set, methods=["PUT"]),
        Route("/forge", forge_get),
        Route("/forge", forge_set, methods=["PUT"]),
        Route("/forge/ssh-keygen", forge_ssh_keygen, methods=["POST"]),
        Route("/vscode", vscode_get),
        Route("/vscode/start", vscode_start_route, methods=["POST"]),
        Route("/vscode/stop", vscode_stop_route, methods=["POST"]),
        Route("/repos", repos_get),
        Route("/repos", repos_set, methods=["PUT"]),
        Route("/issue-status-map", issue_status_map_get),
        Route("/issue-status-map", issue_status_map_set, methods=["PUT"]),
        Route("/accounts", accounts_list),
        Route("/models/catalog", models_catalog),
        Route("/accounts", accounts_save, methods=["POST"]),
        Route("/accounts/oauth/start", oauth_start, methods=["POST"]),
        Route("/accounts/oauth/submit", oauth_submit, methods=["POST"]),
        Route("/accounts/{account_id:str}", accounts_delete, methods=["DELETE"]),
        Route("/secret-allowlist", secret_allowlist_list),
        Route("/secret-allowlist", secret_allowlist_add, methods=["POST"]),
        Route("/secret-allowlist/{entry_id:str}", secret_allowlist_delete, methods=["DELETE"]),
        Route("/hygiene", hygiene_get),
        Route("/hygiene", hygiene_set, methods=["PUT"]),
        Route("/update", update_get),
        Route("/update", update_set, methods=["PUT"]),
        Route("/update/approve", update_approve, methods=["POST"]),
    ]


def build_console(
    store: Store,
    *,
    tenant: str,
    token: str,
    ttyd_base: str | None = None,
    hub: SessionHub | None = None,
    issues: Forge | None = None,
    default_repo: str = "",
    gateway: ModelGateway | None = None,
    decider: Decider | None = None,  # Jev p/ o gate de decomponibilidade do breakdown (#355)
    start_session: Callable[[Run, str], Awaitable[bool]] | None = None,
    budget_usd: float = 0.0,
    wip_limit: int = 0,
    live_models: LiveModels | None = None,
    live_accounts: LiveAccounts | None = None,
    live_secret_allowlist: LiveSecretAllowlist | None = None,
    engine: str = "",
    issue_provider: str = "github",
    issue_providers_configured: Sequence[str] = ("github", "native"),
    forge: str = "github",
    forge_host: str = "",
    forges_configured: Sequence[str] = ("github",),
    repos: Sequence[str] = (),
    github_token_set: bool = False,
    git_transport: str = "https",
    issue_backends: IssueProvidersConfig | None = None,
    model_catalog_get: HttpGetter | None = None,
    restart_daemon: Callable[[], None] | None = None,
) -> Starlette:
    return Starlette(
        routes=console_routes(
            store, tenant=tenant, token=token, ttyd_base=ttyd_base, hub=hub,
            issues=issues, default_repo=default_repo, gateway=gateway, decider=decider,
            start_session=start_session, budget_usd=budget_usd, wip_limit=wip_limit,
            live_models=live_models, live_accounts=live_accounts,
            live_secret_allowlist=live_secret_allowlist, engine=engine,
            issue_provider=issue_provider,
            issue_providers_configured=issue_providers_configured,
            forge=forge,
            forge_host=forge_host,
            forges_configured=forges_configured,
            repos=repos,
            github_token_set=github_token_set,
            git_transport=git_transport,
            issue_backends=issue_backends,
            model_catalog_get=model_catalog_get,
            restart_daemon=restart_daemon,
        )
    )
