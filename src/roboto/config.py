"""Config do sistema — como os valores chegam ao `roboto` (D4/D17).

Fluxo: **ansible-vault** (prod) ou `.env`/compose (dev) → **variáveis de ambiente** → `load_config`
→ `Config` tipado. 1 instância por empresa (D17) ⇒ **um `tenant` por processo**. Nada de segredo no
código; aqui só lemos e validamos. Carregamento retorna `Result` (D1): faltou variável obrigatória
→ `Err` listando o que falta (o "passo de configuração" antes do teste ao vivo).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from roboto.llm.providers import ProviderAccount, accounts_from_json
from roboto.orchestrator.model import Error
from roboto.persona import (
    IMPL_PERSONA_DEFAULT,
    REFINE_PERSONA_DEFAULT,
    resolve_persona,
)
from roboto.result import Err, Ok, Result


@dataclass(frozen=True)
class GithubConfig:
    app_id: str = ""
    private_key: str = ""
    installation_id: str = ""
    webhook_secret: str = ""  # só p/ webhook inbound
    api_token: str = ""  # modo PAT: 1 token p/ git (clone/push) + API (PR/issue), sem App


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    allowlist: frozenset[str]  # user IDs autorizados (D21/M); vazio = ninguém até configurar


@dataclass(frozen=True)
class GitlabConfig:
    """Credenciais do code forge GitLab (Trilha Q). OPCIONAIS: vazio = forge não configurado (não é
    erro) — o default ``github`` segue byte-idêntico. Segredo só via env → config (como o GitHub),
    nunca no código. Mora AQUI (dataclass puro) p/ não criar ciclo config↔factory; a fábrica importa
    daqui. ``bearer=False`` ⇒ header ``PRIVATE-TOKEN`` (PAT); ``True`` ⇒ ``Bearer`` (OAuth)."""

    token: str = ""  # PAT/project/OAuth token (GITLAB_TOKEN)
    host: str = "https://gitlab.com"  # base do GitLab self-managed override (GITLAB_HOST)
    webhook_token: str = ""  # segredo do X-Gitlab-Token do webhook (GITLAB_WEBHOOK_TOKEN)
    bearer: bool = False  # True = Authorization: Bearer (OAuth); False = PRIVATE-TOKEN (PAT)


@dataclass(frozen=True)
class IssueProvidersConfig:
    """Credenciais dos backends de issue SaaS (Trilha P). OPCIONAIS: ausente = provedor não
    configurado (não é erro). Segredo só via env → config (como ``GITHUB_API_TOKEN``), nunca no
    código. O ``build_issue_provider`` falha-rápido no boot se o provedor escolhido não tem cred."""

    jira_base_url: str = ""  # ex.: https://x.atlassian.net (JIRA_BASE_URL)
    jira_email: str = ""  # e-mail da conta (auth Basic) (JIRA_EMAIL)
    jira_api_token: str = ""  # API token de id.atlassian.com (JIRA_API_TOKEN)
    monday_api_token: str = ""  # token da monday API (admin → API) (MONDAY_API_TOKEN)
    trello_key: str = ""  # app key do Trello (trello.com/app-key) (TRELLO_KEY)
    trello_token: str = ""  # token do Trello (trello.com/app-key) (TRELLO_TOKEN)
    # de→para de status POR-PROVEDOR (RF3): nome-nativo-do-board → slug canônico (string). Vazio =
    # usa o default (em inglês) do adapter. Guardamos como ``Mapping[str, str]`` (desacoplado do
    # domínio de issues); a fábrica converte o slug p/ ``StatusCanonico`` (falha se inválido).
    jira_status_map: Mapping[str, str] = field(default_factory=dict)  # JIRA_STATUS_MAP (JSON)
    monday_status_map: Mapping[str, str] = field(default_factory=dict)  # MONDAY_STATUS_MAP (JSON)
    trello_status_map: Mapping[str, str] = field(default_factory=dict)  # TRELLO_STATUS_MAP (JSON)
    # ids das colunas do Monday (board real raramente usa os ids-default). "" = usa o default do
    # adapter (status/tags/person/long_text). RF3.
    monday_status_column: str = ""  # MONDAY_STATUS_COLUMN (coluna de status)
    monday_labels_column: str = ""  # MONDAY_LABELS_COLUMN (coluna de tags/labels)
    monday_people_column: str = ""  # MONDAY_PEOPLE_COLUMN (coluna de pessoas/assignee)
    monday_body_column: str = ""  # MONDAY_BODY_COLUMN (coluna long-text do corpo)


@dataclass(frozen=True)
class ModelsConfig:
    openrouter_api_key: str
    stt_api_key: str = ""  # só p/ áudio (STT); vazio = sem transcrição
    stt_base_url: str = "https://api.openai.com/v1"
    # contas EXTRA de provedor (multi-provedor, trilha O): API direta Anthropic/OpenAI e assinatura.
    # Vêm do app_config (JSON, chave PROVIDER_ACCOUNTS); a conta OpenRouter default é sintetizada em
    # compose a partir de openrouter_api_key. Vazio = só OpenRouter (compat total).
    provider_accounts: tuple[ProviderAccount, ...] = ()


@dataclass(frozen=True)
class Config:
    tenant: str
    database_url: str
    default_repo: str  # repo-alvo das issues do refino via Telegram (owner/name)
    github: GithubConfig
    telegram: TelegramConfig
    models: ModelsConfig
    repos: frozenset[str] = frozenset()  # N repos da instância (D17); vazio = só o default_repo
    lease_seconds: int = 300
    console_token: str = ""  # bearer do console web (D25); vazio = console desabilitado
    engine: str = ""  # ROBOTO_ENGINE: ""=sem motor | stub | claude_code (D22/PoC N3)
    # backend de issue (Trilha P): github (default) | native | jira | monday | trello. Os SaaS
    # exigem credenciais (ver issue_backends). PR/CI SEMPRE no GitHub (issue⊥PR, §8.7).
    issue_provider: str = "github"  # ROBOTO_ISSUE_PROVIDER: github|native|jira|monday|trello
    # code forge dos PR/CI/git (Trilha Q): github (default) | gitlab. EIXO SEPARADO da origem da
    # issue (issue⊥PR, §8.7): a issue pode vir do Jira enquanto os PRs vivem no GitLab. Default
    # github ⇒ byte-idêntico a hoje (GithubForge/GithubPrProvider). ROBOTO_FORGE.
    forge: str = "github"
    # host do code forge p/ self-hosted/Enterprise (GHE, GitLab self-managed); vazio = default do
    # forge (github.com / gitlab.com). Usado no transporte git (clone/push). ROBOTO_FORGE_HOST.
    forge_host: str = ""
    # transporte git (clone/push) do forge (#455 PART 2): "https" (default, token embutido na URL —
    # byte-idêntico a hoje) | "ssh" (deploy key; GIT_SSH_COMMAND + remote git@host:repo.git). SSH só
    # ativa com chave privada presente. ROBOTO_GIT_TRANSPORT.
    git_transport: str = "https"
    # chave PÚBLICA SSH do fleet (deploy key) — texto público, seguro de expor no cockpit. A PRIVADA
    # vive só no app_config/env (selada; lida em runtime/console), não é campo tipado. ROBOTO_SSH_*.
    ssh_public_key: str = ""
    # credenciais dos backends SaaS (Jira/Monday/Trello); vazio = provedor não configurado (P)
    issue_backends: IssueProvidersConfig = field(default_factory=IssueProvidersConfig)
    # credenciais do code forge GitLab (Trilha Q, Q5 #460); vazio = forge não configurado → o
    # default github segue byte-idêntico. GITLAB_TOKEN/GITLAB_HOST/GITLAB_WEBHOOK_TOKEN.
    gitlab: GitlabConfig = field(default_factory=GitlabConfig)
    chat_id: str = ""  # chat padrão p/ perguntas do motor (ROBOTO_CHAT_ID)
    base_branch: str = ""  # base dos PRs (ROBOTO_BASE_BRANCH); "" = DESCOBRE a default do repo-alvo
    # base POR-REPO (#331). ROBOTO_REPO_BASES="org/be:main,org/fe:develop" (backend≠frontend)
    # Repo ausente no mapa cai no base_branch global. Resolve por run.repo nos laços de PR.
    repo_bases: Mapping[str, str] = field(default_factory=dict)
    trigger_label: str = ""  # opt-in por label (ROBOTO_TRIGGER_LABEL); vazio = reage a tudo
    bot_login: str = ""  # opt-in por assignee (ROBOTO_BOT_LOGIN)
    code_intel: bool = True  # liga o MCP code-intel (ide_cc) no motor — economia de token (F)
    browser: bool = True  # liga o MCP Playwright (sobe serviço + navega headless) — ROBOTO_BROWSER
    verbose: bool = False  # log DEBUG + diagnóstico detalhado (testes locais) — ROBOTO_VERBOSE
    ttyd_base: str = ""  # URL do terminal web (ttyd/tmux) p/ o console; vazio = botão desabilitado
    copilot_mode: str = "sdk"  # co-piloto do chat: "sdk" (ClaudeSDKClient) | "tmux" (CLI em tmux,
    # terminal real anexado + feed via transcript). COPILOT_MODE.
    # modelo do REFINO (REFINE_MODEL); vazio = default do motor (qwen). Mix por etapa (trilha I):
    # testar raciocínio forte (ex.: deepseek/deepseek-r1-0528) só no refino.
    refine_model: str = ""
    # modelo do JUDGE (JUDGE_MODEL): review de PR + juiz semântico da issue. Raciocínio puro —
    # "revisor mais forte que o autor" (I/D28). Vazio = default (qwen). Vai pelo gateway OpenRouter.
    judge_model: str = ""
    # overrides dos outros tiers do gateway (trilha I): CHEAP_MODEL (refino/chat barato) e
    # FRONTIER_MODEL (geração forte). Vazio = baseline (qwen). Override cai pro baseline se falhar.
    cheap_model: str = ""
    frontier_model: str = ""
    # teto mensal de gasto de API em US$ (trilha L, D6: ~1 Max ≈ R$550 → ~US$100). 0 = sem teto.
    # alerta em 80%; surfado no cockpit (não bloqueante). ROBOTO_BUDGET_USD.
    budget_usd_month: float = 0.0
    # WIP limit / backpressure (trilha J): máx. de runs ATIVOS por tenant; atingiu → novos ficam na
    # fila até abrir vaga. 0 = sem limite. ROBOTO_WIP_LIMIT.
    wip_limit: int = 0
    # teto de saída por chamada no gateway (L/K): reduz a reserva upfront da OpenRouter (evita 402
    # em request grande). 0 = sem cap. ROBOTO_MAX_TOKENS.
    max_tokens: int = 0
    # chave da busca web (Tavily) usada SÓ no refino (MCP, least-privilege — ver app/mcp_config).
    # Vazio = refino sem busca web. TAVILY_API_KEY. Futuro: SearXNG self-host (ambiente local).
    tavily_api_key: str = ""
    # Jev (System One) como DECISOR degrau-2 (trilha I): modelo via OpenRouter (ex.:
    # typesafe/jev-router). Vazio = sem Jev → gate cai no keyword determinístico. JEV_MODEL.
    jev_model: str = ""
    # Âncora de PAPEL (persona) opcional — A/B atrás de flag (ver roboto/persona.py). Vazio =
    # baseline. "1"/"on" = âncora default; texto = override. REFINE_PERSONA / IMPL_PERSONA.
    refine_persona: str = ""
    impl_persona: str = ""
    # modelo do MOTOR por-repo (#331 p2): backend e frontend podem usar modelos distintos. Separador
    # ';' (o id tem vírgula: "xama,claude-sonnet-4-6"). Repo ausente → modelo global do engine.
    # ROBOTO_REPO_MODELS="org/be:qwen/qwen3-coder;org/fe:xama,claude-sonnet-4-6".
    repo_models: Mapping[str, str] = field(default_factory=dict)
    # persona (âncora de papel) do IMPL por-repo (#331 p2). ';' separa (texto pode ter vírgula).
    # ROBOTO_REPO_PERSONAS="org/fe:você é dev frontend sênior;org/be:1".
    repo_personas: Mapping[str, str] = field(default_factory=dict)
    # higiene de ambiente (#469/#470/#471, ADR #466): limiares DETERMINÍSTICOS da limpeza/guarda.
    # disk_gc_pct: disco ≥ isto → roda GC; disk_abort_pct: disco ≥ isto (após GC) → guarda PRÉ-CI
    # aborta (sem espaço p/ subir serviços); build_cache_cap_gb: teto do build cache do docker;
    # worktree_max_age_days: worktree/clone efêmero sem uso há mais que isto → recolhe.
    disk_gc_pct: float = 85.0  # ROBOTO_DISK_GC_PCT
    disk_abort_pct: float = 92.0  # ROBOTO_DISK_ABORT_PCT
    build_cache_cap_gb: float = 20.0  # ROBOTO_BUILD_CACHE_CAP_GB
    worktree_max_age_days: int = 7  # ROBOTO_WORKTREE_MAX_AGE_DAYS
    # auto-update (ADR-0002, #501): canal observado, repo das releases do fleet, intervalo do tick e
    # token de pull da imagem PRIVADA no GHCR (configurável no cockpit; usado no swap, #502).
    release_channel: str = "stable"  # ROBOTO_RELEASE_CHANNEL (stable/beta/dogfood)
    release_repo: str = "CenturyBoys/roboto"  # ROBOTO_RELEASE_REPO (releases do fleet)
    update_check_interval_s: int = 3600  # ROBOTO_UPDATE_CHECK_INTERVAL_S
    ghcr_pull_token: str = ""  # GHCR_PULL_TOKEN (segredo; pull da imagem privada — #502)


_REQUIRED = (
    "ROBOTO_TENANT",
    "DATABASE_URL",
    "ROBOTO_DEFAULT_REPO",
    "TELEGRAM_BOT_TOKEN",
    "OPENROUTER_API_KEY",
)

# Config que pode vir do .env OU da tela de setup (trilha O) — tudo persiste no banco (fonte única).
# DATABASE_URL e CONSOLE_TOKEN NÃO entram: são bootstrap (só via env; a tela precisa deles).
BOOTSTRAP_KEYS = ("DATABASE_URL", "CONSOLE_TOKEN")
SETTABLE_KEYS: tuple[str, ...] = (
    "ROBOTO_TENANT",
    "ROBOTO_DEFAULT_REPO",
    "ROBOTO_REPOS",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWLIST",
    "OPENROUTER_API_KEY",
    "PROVIDER_ACCOUNTS",  # contas extra de provedor (JSON) — multi-provedor (trilha O)
    "STT_API_KEY",
    "STT_BASE_URL",
    "GITHUB_API_TOKEN",
    "GITHUB_APP_ID",
    "GITHUB_APP_PRIVATE_KEY",
    "GITHUB_APP_INSTALLATION_ID",
    "GITHUB_WEBHOOK_SECRET",
    "LEASE_SECONDS",
    "ROBOTO_ENGINE",
    "ROBOTO_ISSUE_PROVIDER",  # backend de issue (Trilha P): github|native|jira|monday|trello
    "ROBOTO_FORGE",  # code forge dos PR/CI/git (Trilha Q): github|gitlab — eixo separado da issue
    "ROBOTO_FORGE_HOST",  # host do forge self-hosted/Enterprise (GHE/GitLab self-managed) — Q2
    "ROBOTO_GIT_TRANSPORT",  # transporte git: https (default) | ssh (deploy key) — #455 PART 2
    "ROBOTO_SSH_PUBLIC_KEY",  # chave SSH pública do fleet (deploy key) — texto público, não segredo
    "ROBOTO_SSH_PRIVATE_KEY",  # chave SSH privada do fleet — SEGREDO (selada em repouso)
    "GITLAB_TOKEN",  # PAT/project/OAuth token do code forge GitLab (Trilha Q, Q5) — segredo
    "GITLAB_HOST",  # base do GitLab self-managed (default https://gitlab.com) — Q5 (não é segredo)
    "GITLAB_WEBHOOK_TOKEN",  # segredo do X-Gitlab-Token do webhook GitLab (Trilha Q, Q5) — segredo
    "JIRA_BASE_URL",  # site do Jira (ex.: https://x.atlassian.net) — backend SaaS (trilha P)
    "JIRA_EMAIL",  # e-mail da conta Jira (auth Basic) — backend SaaS
    "JIRA_API_TOKEN",  # API token do Jira (id.atlassian.com) — backend SaaS
    "MONDAY_API_TOKEN",  # token da monday API (admin → API) — backend SaaS
    "TRELLO_KEY",  # app key do Trello (trello.com/app-key) — backend SaaS
    "TRELLO_TOKEN",  # token do Trello (trello.com/app-key) — backend SaaS
    "JIRA_STATUS_MAP",  # de→para de status do Jira (JSON nome-nativo→slug) — RF3
    "MONDAY_STATUS_MAP",  # de→para de status do Monday (JSON nome-nativo→slug) — RF3
    "MONDAY_STATUS_COLUMN",  # id da coluna de status do Monday (override do default) — RF3
    "MONDAY_LABELS_COLUMN",  # id da coluna de tags/labels do Monday (override) — RF3
    "MONDAY_PEOPLE_COLUMN",  # id da coluna de pessoas/assignee do Monday (override) — RF3
    "MONDAY_BODY_COLUMN",  # id da coluna long-text do corpo do Monday (override) — RF3
    "TRELLO_STATUS_MAP",  # de→para de status do Trello (JSON nome-da-list→slug) — RF3
    "ROBOTO_CHAT_ID",
    "ROBOTO_BASE_BRANCH",
    "ROBOTO_REPO_BASES",  # base POR-REPO (#331): "org/be:main,org/fe:develop"
    "ROBOTO_REPO_MODELS",  # modelo do motor POR-REPO (#331 p2); ';' separa
    "ROBOTO_REPO_PERSONAS",  # persona do impl POR-REPO (#331 p2); ';' separa
    "ROBOTO_ENGINE_IDLE_TIMEOUT",  # segundos sem evento → stall (subir p/ aguentar backoff)
    "ROBOTO_TRIGGER_LABEL",
    "ROBOTO_BOT_LOGIN",
    "ROBOTO_CODE_INTEL",
    "ROBOTO_BROWSER",  # liga o MCP Playwright (browser headless) no impl/gerente — reproduzir UI
    "ROBOTO_VERBOSE",  # log DEBUG + diagnóstico (testes locais / correção de falhas nossas)
    "ROBOTO_ZOMBIE_TIMEOUT",  # s sem evento num run RUNNING → watchdog mata (0 = auto: idle*3)
    "TTYD_BASE",
    "COPILOT_MODE",
    "REFINE_MODEL",
    "JUDGE_MODEL",
    "CHEAP_MODEL",
    "FRONTIER_MODEL",
    "ROBOTO_ENGINE_MODEL",  # modelo do motor de código (impl) — switcher ao vivo (trilha I)
    "ROBOTO_STRONG_MODEL",  # tier forte / resgate ao travar — switcher ao vivo
    "ROBOTO_MANAGER_MODEL",  # motor-gerente (escada worker→gerente→humano, #322) — forte/agêntico
    "ROBOTO_BUDGET_USD",
    "ROBOTO_COST_PER_MTOK",  # $/Mtok p/ estimar custo (ajustar ao modelo ativo) — anti-burn
    "ROBOTO_DRIVER_MAX_FAILS",  # backoff: driver para de re-despachar issue após N falhas (0=off)
    "ROBOTO_CLOSE_MINORS",  # polir ressalvas MENORES num PR aprovado (toggle cockpit) — 1 passada
    "ROBOTO_EPIC_AUTOCLOSE",  # review de fechamento: completo→fecha épico; lacuna→abre follow-up
    "ROBOTO_AUTO_MERGE",  # auto-merge de PR aprovado+CI verde (toggle cockpit) — inverte D7 (off)
    "ROBOTO_WIP_LIMIT",
    "ROBOTO_MAX_TOKENS",
    "ROBOTO_AUTONOMY",  # régua de autonomia (careful/normal/free) — configurável ao vivo (trilha O)
    "TAVILY_API_KEY",
    "JEV_MODEL",
    "REFINE_PERSONA",
    "IMPL_PERSONA",
    "ROBOTO_DISK_GC_PCT",  # higiene (#469): disco ≥ % → roda GC do docker
    "ROBOTO_DISK_ABORT_PCT",  # higiene (#469): disco ≥ % (após GC) → guarda PRÉ-CI aborta
    "ROBOTO_BUILD_CACHE_CAP_GB",  # higiene (#470): teto do build cache do docker
    "ROBOTO_WORKTREE_MAX_AGE_DAYS",  # higiene (#471): idade máx. de worktree/clone efêmero
    "ROBOTO_HYGIENE_INTERVAL_S",  # higiene (#472): intervalo do agente periódico (default 1800s)
    "ROBOTO_RELEASE_CHANNEL",  # auto-update (#501): canal observado (stable/beta/dogfood)
    "ROBOTO_RELEASE_REPO",  # auto-update (#501): repo das releases do fleet
    "ROBOTO_UPDATE_CHECK_INTERVAL_S",  # auto-update (#501): intervalo do tick de verificação
    "GHCR_PULL_TOKEN",  # auto-update (#502): token de pull da imagem privada no GHCR (segredo)
)


def missing_required(env: Mapping[str, str]) -> list[str]:
    """Chaves obrigatórias ausentes (vazio = config completa). Usado p/ decidir o modo setup."""
    missing = [k for k in _REQUIRED if not env.get(k)]
    has_app = bool(
        env.get("GITHUB_APP_ID")
        and env.get("GITHUB_APP_PRIVATE_KEY")
        and env.get("GITHUB_APP_INSTALLATION_ID")
    )
    if not env.get("GITHUB_API_TOKEN") and not has_app:
        missing.append("GITHUB_API_TOKEN")  # ou o conjunto GITHUB_APP_* completo
    return missing


def active_forge_token(config: Config) -> str:
    """Token do forge ATIVO p/ o transporte git (clone/push): ``gitlab`` ⇒ o GITLAB_TOKEN; qualquer
    outro (``github``, default) ⇒ o GITHUB_API_TOKEN. Default forge=github ⇒ token do GitHub
    (byte-idêntico a hoje). Pura e determinística — não logar o retorno (é segredo)."""
    if config.forge == "gitlab":
        return config.gitlab.token
    return config.github.api_token


def config_status(env: Mapping[str, str]) -> dict[str, object]:
    """Resumo p/ a tela de setup: o que falta e o que já está preenchido (sem expor valores)."""
    missing = missing_required(env)
    present = [k for k in SETTABLE_KEYS if env.get(k)]
    return {"configured": not missing, "missing": missing, "present": present}


def settable_from_env(env: Mapping[str, str]) -> dict[str, str]:
    """Valores setáveis presentes no env — o que o boot SEMEIA no banco (origem env -> registro)."""
    return {k: env[k] for k in SETTABLE_KEYS if env.get(k)}


def _allowlist(raw: str) -> frozenset[str]:
    return frozenset(p.strip() for p in raw.split(",") if p.strip())


def _parse_repo_map(raw: str, sep: str = ",") -> dict[str, str]:
    """Parseia ``repo:valor`` separados por ``sep`` → ``{repo: valor}`` (#331). ``repo`` é
    ``owner/name`` (tem ``/`` mas NÃO ``:``) → split no PRIMEIRO ``:``. Entradas sem ``:`` ou com
    repo/valor vazio são ignoradas. ``sep=';'`` p/ valores que contêm vírgula (ex.: id de modelo
    ``xama,claude-sonnet-4-6``); ``sep=','`` p/ valores simples (branch)."""
    out: dict[str, str] = {}
    for item in raw.split(sep):
        item = item.strip()
        if ":" not in item:
            continue
        repo, val = item.split(":", 1)
        repo, val = repo.strip(), val.strip()
        if repo and val:
            out[repo] = val
    return out


def _parse_repo_bases(raw: str) -> dict[str, str]:
    """Base por-repo (#331): ``org/be:main,org/fe:develop`` (valor simples → separador vírgula)."""
    return _parse_repo_map(raw, ",")


def _parse_status_map(raw: str) -> Mapping[str, str] | None:
    """Parseia um de→para de status (RF3): JSON objeto ``{nome-nativo: slug-canônico}``, ambos
    strings. Vazio/ausente → ``{}``. ``None`` sinaliza INVÁLIDO (JSON malformado, ou não-objeto, ou
    valor/chave que não seja string) — o chamador (``load_config``) transforma em ``Err`` falando o
    nome da env var. Guardamos o slug como texto (desacoplado do domínio); a fábrica o valida."""
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    out: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return None
        out[key] = value
    return out


def load_config(env: Mapping[str, str]) -> Result[Config, Error]:
    """Monta o `Config` a partir de um mapa de ambiente (injetável em teste)."""
    missing = [k for k in _REQUIRED if not env.get(k)]
    if missing:
        return Err(Error("config", f"variáveis ausentes: {', '.join(missing)}"))

    lease_raw = env.get("LEASE_SECONDS", "300")
    if not lease_raw.isdigit():
        return Err(Error("config", f"LEASE_SECONDS inválido: {lease_raw!r}"))

    budget_raw = env.get("ROBOTO_BUDGET_USD", "0")
    try:
        budget_usd = float(budget_raw)
    except ValueError:
        return Err(Error("config", f"ROBOTO_BUDGET_USD inválido: {budget_raw!r}"))

    wip_raw = env.get("ROBOTO_WIP_LIMIT", "0")
    if not wip_raw.isdigit():
        return Err(Error("config", f"ROBOTO_WIP_LIMIT inválido: {wip_raw!r}"))

    maxtok_raw = env.get("ROBOTO_MAX_TOKENS", "0")
    if not maxtok_raw.isdigit():
        return Err(Error("config", f"ROBOTO_MAX_TOKENS inválido: {maxtok_raw!r}"))

    # higiene de ambiente (#469/#470/#471): limiares numéricos — falha-rápido se inválidos.
    gc_pct_raw = env.get("ROBOTO_DISK_GC_PCT", "85")
    abort_pct_raw = env.get("ROBOTO_DISK_ABORT_PCT", "92")
    cache_cap_raw = env.get("ROBOTO_BUILD_CACHE_CAP_GB", "20")
    try:
        disk_gc_pct = float(gc_pct_raw)
        disk_abort_pct = float(abort_pct_raw)
        build_cache_cap_gb = float(cache_cap_raw)
    except ValueError:
        return Err(Error("config", "limiares de higiene inválidos (GC_PCT/ABORT_PCT/CACHE_CAP)"))
    wt_age_raw = env.get("ROBOTO_WORKTREE_MAX_AGE_DAYS", "7")
    if not wt_age_raw.isdigit():
        return Err(Error("config", f"ROBOTO_WORKTREE_MAX_AGE_DAYS inválido: {wt_age_raw!r}"))

    # auto-update (#501): canal validado por enum; intervalo numérico.
    release_channel = env.get("ROBOTO_RELEASE_CHANNEL", "stable")
    if release_channel not in ("stable", "beta", "dogfood"):
        msg = f"ROBOTO_RELEASE_CHANNEL inválido: {release_channel!r} (stable/beta/dogfood)"
        return Err(Error("config", msg))
    upd_raw = env.get("ROBOTO_UPDATE_CHECK_INTERVAL_S", "3600")
    if not upd_raw.isdigit():
        return Err(Error("config", f"ROBOTO_UPDATE_CHECK_INTERVAL_S inválido: {upd_raw!r}"))

    # de→para de status POR-PROVEDOR (RF3): JSON objeto nome-nativo→slug. Malformado = falha-rápido.
    jira_status_map = _parse_status_map(env.get("JIRA_STATUS_MAP", ""))
    if jira_status_map is None:
        return Err(Error("config", "JIRA_STATUS_MAP inválido: espere um objeto JSON string→string"))
    monday_status_map = _parse_status_map(env.get("MONDAY_STATUS_MAP", ""))
    if monday_status_map is None:
        msg = "MONDAY_STATUS_MAP inválido: espere um objeto JSON string→string"
        return Err(Error("config", msg))
    trello_status_map = _parse_status_map(env.get("TRELLO_STATUS_MAP", ""))
    if trello_status_map is None:
        msg = "TRELLO_STATUS_MAP inválido: espere um objeto JSON string→string"
        return Err(Error("config", msg))

    # auth do GitHub: modo PAT (GITHUB_API_TOKEN) OU GitHub App completo (D27/N3)
    has_app = bool(
        env.get("GITHUB_APP_ID")
        and env.get("GITHUB_APP_PRIVATE_KEY")
        and env.get("GITHUB_APP_INSTALLATION_ID")
    )
    if not env.get("GITHUB_API_TOKEN") and not has_app:
        msg = "defina GITHUB_API_TOKEN (modo PAT) ou o conjunto GITHUB_APP_* completo"
        return Err(Error("config", msg))

    return Ok(
        Config(
            tenant=env["ROBOTO_TENANT"],
            database_url=env["DATABASE_URL"],
            default_repo=env["ROBOTO_DEFAULT_REPO"],
            github=GithubConfig(
                app_id=env.get("GITHUB_APP_ID", ""),
                # tolera PEM em uma linha (\n escapado) vindo do vault/env
                private_key=env.get("GITHUB_APP_PRIVATE_KEY", "").replace("\\n", "\n"),
                installation_id=env.get("GITHUB_APP_INSTALLATION_ID", ""),
                webhook_secret=env.get("GITHUB_WEBHOOK_SECRET", ""),
                api_token=env.get("GITHUB_API_TOKEN", ""),
            ),
            telegram=TelegramConfig(
                bot_token=env["TELEGRAM_BOT_TOKEN"],
                allowlist=_allowlist(env.get("TELEGRAM_ALLOWLIST", "")),
            ),
            repos=(
                _allowlist(env.get("ROBOTO_REPOS", "")) or frozenset({env["ROBOTO_DEFAULT_REPO"]})
            ),
            models=ModelsConfig(
                openrouter_api_key=env["OPENROUTER_API_KEY"],
                stt_api_key=env.get("STT_API_KEY", ""),
                stt_base_url=env.get("STT_BASE_URL", "https://api.openai.com/v1"),
                provider_accounts=tuple(accounts_from_json(env.get("PROVIDER_ACCOUNTS", ""))),
            ),
            lease_seconds=int(lease_raw),
            console_token=env.get("CONSOLE_TOKEN", ""),
            engine=env.get("ROBOTO_ENGINE", ""),
            issue_provider=env.get("ROBOTO_ISSUE_PROVIDER", "github"),
            forge=env.get("ROBOTO_FORGE", "github"),  # code forge dos PR/CI/git (Trilha Q)
            forge_host=env.get("ROBOTO_FORGE_HOST", ""),  # host self-hosted/Enterprise (Q2)
            git_transport=env.get("ROBOTO_GIT_TRANSPORT", "https"),  # https (default) | ssh (#455)
            ssh_public_key=env.get("ROBOTO_SSH_PUBLIC_KEY", ""),  # deploy key pública (não segredo)
            issue_backends=IssueProvidersConfig(
                jira_base_url=env.get("JIRA_BASE_URL", ""),
                jira_email=env.get("JIRA_EMAIL", ""),
                jira_api_token=env.get("JIRA_API_TOKEN", ""),
                monday_api_token=env.get("MONDAY_API_TOKEN", ""),
                trello_key=env.get("TRELLO_KEY", ""),
                trello_token=env.get("TRELLO_TOKEN", ""),
                jira_status_map=jira_status_map,
                monday_status_map=monday_status_map,
                trello_status_map=trello_status_map,
                monday_status_column=env.get("MONDAY_STATUS_COLUMN", ""),
                monday_labels_column=env.get("MONDAY_LABELS_COLUMN", ""),
                monday_people_column=env.get("MONDAY_PEOPLE_COLUMN", ""),
                monday_body_column=env.get("MONDAY_BODY_COLUMN", ""),
            ),
            gitlab=GitlabConfig(
                token=env.get("GITLAB_TOKEN", ""),
                host=env.get("GITLAB_HOST", "https://gitlab.com"),
                webhook_token=env.get("GITLAB_WEBHOOK_TOKEN", ""),
            ),
            chat_id=env.get("ROBOTO_CHAT_ID", ""),
            base_branch=env.get("ROBOTO_BASE_BRANCH", ""),  # "" = descobre a default do repo-alvo
            repo_bases=_parse_repo_bases(env.get("ROBOTO_REPO_BASES", "")),
            repo_models=_parse_repo_map(env.get("ROBOTO_REPO_MODELS", ""), ";"),
            repo_personas=_parse_repo_map(env.get("ROBOTO_REPO_PERSONAS", ""), ";"),
            disk_gc_pct=disk_gc_pct,
            disk_abort_pct=disk_abort_pct,
            build_cache_cap_gb=build_cache_cap_gb,
            worktree_max_age_days=int(wt_age_raw),
            release_channel=release_channel,
            release_repo=env.get("ROBOTO_RELEASE_REPO", "CenturyBoys/roboto"),
            update_check_interval_s=int(upd_raw),
            ghcr_pull_token=env.get("GHCR_PULL_TOKEN", ""),
            trigger_label=env.get("ROBOTO_TRIGGER_LABEL", ""),
            bot_login=env.get("ROBOTO_BOT_LOGIN", ""),
            code_intel=env.get("ROBOTO_CODE_INTEL", "1") not in ("0", "false", "no"),
            browser=env.get("ROBOTO_BROWSER", "1") not in ("0", "false", "no"),
            verbose=env.get("ROBOTO_VERBOSE", "0") not in ("0", "false", "no", ""),
            ttyd_base=env.get("TTYD_BASE", ""),
            copilot_mode=env.get("COPILOT_MODE", "sdk"),
            refine_model=env.get("REFINE_MODEL", ""),
            judge_model=env.get("JUDGE_MODEL", ""),
            cheap_model=env.get("CHEAP_MODEL", ""),
            frontier_model=env.get("FRONTIER_MODEL", ""),
            budget_usd_month=budget_usd,
            wip_limit=int(wip_raw),
            max_tokens=int(maxtok_raw),
            tavily_api_key=env.get("TAVILY_API_KEY", ""),
            jev_model=env.get("JEV_MODEL", ""),
            refine_persona=resolve_persona(
                env.get("REFINE_PERSONA", ""), REFINE_PERSONA_DEFAULT
            ),
            impl_persona=resolve_persona(env.get("IMPL_PERSONA", ""), IMPL_PERSONA_DEFAULT),
        )
    )
