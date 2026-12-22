"""App ASGI único: console (D25) + webhook do GitHub (inbound) no mesmo processo.

Mesmo backend (store) para tudo — Telegram, console e webhook não mantêm estado próprio. O webhook
valida HMAC (D21) e faz ingest idempotente; o console usa bearer + isolamento por empresa.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from roboto.app.live_accounts import LiveAccounts
from roboto.app.live_models import LiveModels
from roboto.app.live_secret_allowlist import LiveSecretAllowlist
from roboto.app.session_hub import SessionHub
from roboto.config import Config
from roboto.github.webhook import (
    GithubWebhookIngestor,
    WebhookIngestor,
    handle_webhook_for,
)
from roboto.issues.factory import GitlabConfig, configured_forges, configured_issue_providers
from roboto.issues.gitlab_webhook import GitlabWebhookIngestor
from roboto.issues.port import Forge
from roboto.llm.decide import Decider
from roboto.llm.port import ModelGateway
from roboto.orchestrator.model import Run
from roboto.orchestrator.store import Store
from roboto.result import Err
from roboto.web.console import console_routes


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _gitlab_cfg_for(config: Config) -> GitlabConfig | None:
    """``GitlabConfig`` do code forge GitLab a partir do ``config`` (trilha Q). Sem token ⇒ ``None``
    ⇒ gitlab não é selecionável no cockpit e o default github segue byte-idêntico; com token ⇒ o
    cockpit habilita o card "Code forge" (via ``configured_forges``)."""
    return config.gitlab if config.gitlab.token else None


def _gitlab_webhook_token_for(config: Config) -> str:
    """Token flat do webhook GitLab (comparado ao ``X-Gitlab-Token``), vindo de
    ``GITLAB_WEBHOOK_TOKEN``. Vazio (operador ainda não configurou) ⇒ o ``GitlabWebhookIngestor``
    recusa toda entrada (fail-closed)."""
    return config.gitlab.webhook_token


def _ingestor_for(config: Config) -> tuple[WebhookIngestor, str]:
    """Seleciona o ``WebhookIngestor`` + o segredo por ``config.forge`` (Trilha Q, Q3). ``github``
    (default) → ``GithubWebhookIngestor`` com o ``webhook_secret`` de hoje (caminho byte-idêntico);
    ``gitlab`` → ``GitlabWebhookIngestor`` com o ``GITLAB_WEBHOOK_TOKEN`` (fail-closed se vazio)."""
    if config.forge == "gitlab":
        return GitlabWebhookIngestor(config.tenant), _gitlab_webhook_token_for(config)
    return (
        GithubWebhookIngestor(
            config.tenant, trigger_label=config.trigger_label, bot_login=config.bot_login
        ),
        config.github.webhook_secret,
    )


def build_app(
    store: Store,
    *,
    config: Config,
    now: Callable[[], datetime] = _now_utc,
    hub: SessionHub | None = None,
    issue_source: Forge | None = None,
    gateway: ModelGateway | None = None,
    decider: Decider | None = None,  # Jev p/ o gate de decomponibilidade do breakdown (#355)
    start_session: Callable[[Run, str], Awaitable[bool]] | None = None,
    live_models: LiveModels | None = None,
    live_accounts: LiveAccounts | None = None,
    live_secret_allowlist: LiveSecretAllowlist | None = None,
) -> Starlette:
    ingestor, webhook_secret = _ingestor_for(config)

    async def webhook(request: Request) -> JSONResponse:
        body = await request.body()
        result = await handle_webhook_for(
            ingestor,
            secret=webhook_secret,
            headers=request.headers,
            body=body,
            store=store,
            now=now(),
            repos=config.repos,
        )
        if isinstance(result, Err):
            status = 401 if result.error.kind == "invalid_signature" else 400
            return JSONResponse({"error": result.error.message}, status_code=status)
        run = result.value
        return JSONResponse(
            {"accepted": True, "run_id": run.id if run is not None else None}, status_code=202
        )

    routes = console_routes(
        store, tenant=config.tenant, token=config.console_token,
        ttyd_base=config.ttyd_base or None, hub=hub,
        issues=issue_source, default_repo=config.default_repo, gateway=gateway, decider=decider,
        start_session=start_session, budget_usd=config.budget_usd_month,
        wip_limit=config.wip_limit, live_models=live_models, live_accounts=live_accounts,
        live_secret_allowlist=live_secret_allowlist,
        engine=config.engine, issue_provider=config.issue_provider,
        # origens SELECIONÁVEIS no cockpit: github/native + cada SaaS com credencial presente (P).
        issue_providers_configured=configured_issue_providers(config.issue_backends),
        # code forge (trilha Q, #456): forge em execução + os SELECIONÁVEIS (github sempre; gitlab
        # só com credencial — a fiação real do GitlabConfig é a Q5 #460, por ora None → só github).
        forge=config.forge,
        forge_host=config.forge_host,  # host self-hosted/Enterprise p/ a URL de display (Q6)
        forges_configured=configured_forges(gitlab=_gitlab_cfg_for(config)),
        # repos do fleet + credencial git (card "Repositórios do fleet", #455): os valores BOOTADOS
        # (base do pending_restart) + se há token do forge configurado (UI mostra "✓ definido").
        repos=sorted(config.repos),
        github_token_set=bool(config.github.api_token),
        # transporte git bootado (#455 PART 2): https (default) | ssh — base do pending_restart.
        git_transport=config.git_transport,
        # config de boot dos SaaS (RF3): base do de→para editável e do pending_restart do mapa.
        issue_backends=config.issue_backends,
    )
    routes.append(Route("/webhook", webhook, methods=["POST"]))
    return Starlette(routes=routes)
