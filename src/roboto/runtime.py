"""Entrypoint do daemon (D3): liga config -> store -> adapters -> servidor ASGI + laços.

Config vive no **banco** (fonte única, trilha O). O boot **semeia** o `.env` no banco (origem env
vira registro) e lê a config efetiva de lá. Se faltar algo obrigatório, sobe em **modo setup**
(cockpit + tela de config) em vez de morrer; quando a config fica completa, recarrega e sobe os
laços. `DATABASE_URL`/`CONSOLE_TOKEN` são bootstrap: só via env.

Glue fino (não coberto por tier-1: exige Postgres + uvicorn + credenciais). A lógica de cada peça é
testada isoladamente. Rode com `python -m roboto`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime

from roboto.app.compose import build_adapters
from roboto.app.live_accounts import AccountSink, LiveAccounts
from roboto.app.live_models import LiveModels, SwitchableEngine
from roboto.app.live_secret_allowlist import LiveSecretAllowlist
from roboto.app.loops import (
    poll_tick,
    process_clone_reaper,
    process_doc_audit_tick,
    process_driver_tick,
    process_hygiene_tick,
    process_postmortem_tick,
    process_refine_tick,
    process_run_tick,
    process_stall_watchdog,
    process_worktree_reaper,
    run_periodic,
)
from roboto.app.mcp_config import build_mcp_servers
from roboto.app.session_hub import SessionHub
from roboto.app.update_check import fetch_releases, process_update_check_tick
from roboto.config import (
    BOOTSTRAP_KEYS,
    Config,
    active_forge_token,
    load_config,
    settable_from_env,
)
from roboto.engines.port import CodingEngine
from roboto.engines.stub import StubEngine
from roboto.issues.factory import (
    GitlabConfig,
    build_forge,
    build_issue_provider,
    build_pr_provider,
)
from roboto.issues.forge_urls import pr_url
from roboto.issues.native_mirror import (
    FsIssueMirror,
    GitIssueMirror,
    IssueMirror,
    SubprocessMirrorGit,
)
from roboto.issues.port import IssueId
from roboto.llm.decide import Decider
from roboto.orchestrator.core import publish_outbox, sweep
from roboto.orchestrator.model import GithubEvent, Run, RunState
from roboto.orchestrator.pg_store import PostgresStore
from roboto.orchestrator.secretbox import ConfigCipher
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok
from roboto.web.app import build_app
from roboto.web.setup import build_setup_app

_PORT = 8080

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


# Persona do agente de RESOLUÇÃO (needs-human): parceiro de decisão, não implementador.
_RESOLVE_PERSONA = (
    "Você é um PARCEIRO DE RESOLUÇÃO. Esta issue foi encaminhada pro humano porque o fleet NÃO "
    "consegue VERIFICÁ-LA sozinho (device físico real, QA manual ou decisão de produto). Seu "
    "objetivo NÃO é implementar — é ajudar o humano a DECIDIR e DOCUMENTAR: pesquise alternativas "
    "(device farm, BrowserStack, QA manual, mock, adiar), exponha trade-offs claros, rascunhe o "
    "plano. Se a solução tiver parte VERIFICÁVEL (ex.: um e2e), proponha-a como issue nova pro "
    "fleet executar (via gh). Ao fim, quando decidirem: poste a decisão como comentário na issue "
    "(gh), e FECHE a needs-human (gh issue close) OU abra o follow-up. Você NÃO encosta no "
    "irredutível (não há celular físico aqui) — ajuda a escolher o caminho e registra.\n\n"
    "VOCÊ PODE organizar/consolidar issues (ler outras com gh, criar uma canônica, comentar e "
    "FECHAR as duplicadas apontando pra ela). Mas, ANTES de QUALQUER ação destrutiva/em lote "
    "(fechar/editar/consolidar/deletar issue), APRESENTE o plano completo em texto — "
    "'vou fechar #X, #Y e criar #Z — confirma?' — e ESPERE o 'sim' do humano. Ao executar, "
    "AGRUPE os fechamentos num ÚNICO comando (ex.: um `gh` com os closes encadeados) pra "
    "confirmar de uma vez. Observação: issue no GitHub não se DELETA (só fecha) — fechar é "
    "reversível e preserva o histórico; prefira sempre fechar+linkar à canônica."
)


def _probe_chromium() -> bool:
    """Sobe o chromium do Playwright headless e confere que ele RESPONDE (binário existe + libs de
    sistema OK). True = saudável. Determinístico, sem rede. Chamado 1x no boot (preflight)."""
    import glob
    import subprocess

    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.expanduser(
        "~/.cache/ms-playwright"
    )
    # Playwright novo (Chrome for Testing) instala em `chrome-linux64/chrome`; o antigo em
    # `chrome-linux/chrome`. Glob cobre os dois (senão falso-negativo "chromium não sobe").
    cands = sorted(glob.glob(f"{base}/chromium-*/chrome-linux*/chrome"))
    if not cands:
        return False
    try:
        r = subprocess.run(  # noqa: S603 — binário fixo do playwright, args fixos
            [cands[-1], "--headless", "--no-sandbox", "--disable-gpu", "--version"],
            capture_output=True, timeout=30,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


async def _run_daemon(config: Config, store: Store) -> None:
    # VERBOSE (ROBOTO_VERBOSE): sobe o logger `roboto` p/ DEBUG — testes locais e correção de falhas
    # nossas (ver os pontos: claim, stall, watchdog, refresh de token). Garante um handler se o
    # ambiente não configurou logging (fora do uvicorn). Off = INFO (barulho mínimo em produção).
    if config.verbose:
        _root = logging.getLogger("roboto")
        _root.setLevel(logging.DEBUG)
        if not logging.getLogger().handlers:
            logging.basicConfig(level=logging.DEBUG)
        logger.info("modo VERBOSE ligado (DEBUG) — diagnóstico detalhado")

    adapters = build_adapters(config, store)  # router inclui telegram_question
    # porta de issue (Trilha P): os ticks (poll/refine/comment/driver/…) falam com a PORTA, não com
    # o client GitHub direto. Criada AQUI (fora do bloco do motor) pois o `_poll` do Telegram a usa
    # e roda em qualquer engine. O `_forge` (issue + PR na mesma superfície) também sobe aqui pois o
    # `build_app`/console o consome fora do bloco do motor; o `_pr_provider` fica no bloco do motor.
    # Seletor de backend de issue (Trilha P, #448): default "github" ⇒ EXATAMENTE os objetos de
    # hoje (GithubIssueProvider/GithubForge). "native" ⇒ issue nativa (pg + espelho git) e, pelo
    # CompositeForge, PRs AINDA no GitHub (issue⊥PR, §8.7). O `_pr_provider` (code forge) é sempre
    # GitHub (mais abaixo, no bloco do motor). SaaS (jira/monday/trello) montam o cliente httpx
    # das credenciais em `config.issue_backends`; sem cred → falha-rápido no boot (ValueError).
    _native_store = store.native_issue_store()
    # espelho git do backend nativo (só usado no modo "native"): grava .roboto/issues/NNNN.md sob
    # /work/<repo> e commita (push off por default, D7). O cwd do git é o checkout do repo-alvo.
    _issue_mirror: IssueMirror = GitIssueMirror(
        FsIssueMirror(root="/work"), SubprocessMirrorGit(), push=False
    )
    _issue_provider = build_issue_provider(
        config.issue_provider,
        github_client=adapters.github,
        native_store=_native_store,
        tenant=config.tenant,
        mirror=_issue_mirror,
        saas=config.issue_backends,  # credenciais dos backends SaaS (Jira/Monday/Trello)
    )
    # code forge dos PR/CI/git (Trilha Q, #456): default "github" ⇒ byte-idêntico a hoje
    # (GithubForge/GithubPrProvider). "gitlab" sobe o GitlabForge SE houver credencial. Credencial
    # vem do `config.gitlab` (GITLAB_TOKEN/GITLAB_HOST, Q5 #460); sem token ⇒ None ⇒ github-only
    # inalterado (e a fábrica falha-rápido no boot se forge=gitlab sem credencial).
    _gitlab_cfg: GitlabConfig | None = config.gitlab if config.gitlab.token else None
    _forge = build_forge(
        config.issue_provider,
        forge=config.forge,
        github_client=adapters.github,
        native_store=_native_store,
        tenant=config.tenant,
        mirror=_issue_mirror,
        saas=config.issue_backends,
        gitlab=_gitlab_cfg,
    )
    hub = SessionHub()  # sessões vivas do co-piloto (Fatia 5); o driver interativo as registra

    # switcher de modelo por etapa (trilha I): troca sem restart. Valores iniciais = config/env;
    # os motores (impl/refino) são registrados abaixo quando construídos. Gateway já plugado.
    live_models = LiveModels(
        store, adapters.gateway, _now,
        {
            "CHEAP_MODEL": config.cheap_model,
            "JUDGE_MODEL": config.judge_model,
            "FRONTIER_MODEL": config.frontier_model,
            "REFINE_MODEL": config.refine_model,
            "ROBOTO_ENGINE_MODEL": os.environ.get("ROBOTO_ENGINE_MODEL", ""),
            "ROBOTO_STRONG_MODEL": os.environ.get("ROBOTO_STRONG_MODEL", ""),
            "JEV_MODEL": config.jev_model,
        },
        accounts=adapters.accounts,  # base do roteamento visível + validação do card (#455)
    )

    # contas de provedor ao vivo (multi-provedor, trilha O): CRUD + hot-reload. Sinks = gateway +
    # motores (appendados quando construídos abaixo) + o switcher (p/ o card refletir contas novas).
    # Mesma lista por referência — requests só chegam pós-boot, então os motores já estão lá.
    account_sinks: list[AccountSink] = [adapters.gateway, live_models]
    live_accounts = LiveAccounts(store, _now, adapters.accounts, account_sinks)

    # allowlist do secret-scan ao vivo (H, #455): o humano marca valores/arquivos PÚBLICOS (ex.:
    # Firebase Web API key) como seguros no cockpit — o secret-scan passa a ignorá-los, sem abrir
    # brecha p/ segredos reais. Carrega do app_config (byte-idêntico a hoje quando vazio). O MESMO
    # objeto é lido pelo cockpit (CRUD) e pelos ticks do ciclo (scan_diff) — editar vale na hora.
    live_secret_allowlist = LiveSecretAllowlist.from_config(
        store, _now, await store.get_app_config()
    )

    async def start_live_session(run: Run, initial_prompt: str) -> bool:
        """Abre uma sessão viva/steerable sob demanda para `run`, ligando o driver
        interativo (`drive_session`/`ClaudeSDKClient`) como task de fundo — é o que
        faz o chat do cockpit "conversar com a sessão viva". Idempotente; recusa se
        o motor não for o claude_code ou se o run estiver em RUNNING (tocado pelo
        ciclo automático), p/ não rodar dois motores no mesmo /work/{repo}."""
        if config.engine != "claude_code":
            return False
        if hub.get(run.id) is not None:
            return True  # já viva
        if run.state is RunState.RUNNING:
            return False  # ocupado pelo ciclo batch
        use_tmux = config.copilot_mode == "tmux"
        hub.open(run.id)  # abre já: a próxima mensagem do chat acha a LiveSession (sem corrida)
        # refino é read-only (lê p/ fundamentar, não implementa) — vale nos dois drivers
        read_only = run.agent == "refine"
        # busca web (Tavily): refino (fundamentar issue, #203) E resolução (pesquisar alternativas:
        # device farm/QA/workaround p/ o handoff). Web = agente que DECIDE, não que implementa.
        web = run.agent in ("refine", "resolve")
        mcp: dict[str, object] | None = build_mcp_servers(
            code_intel=config.code_intel, tavily_key=config.tavily_api_key, web=web
        )

        # injeta o contexto da issue (repo + #N + corpo) ANTES da mensagem do humano — senão o
        # motor não sabe de qual issue a conversa trata, mesmo o chat tendo sido aberto nela.
        prompt = initial_prompt
        if run.issue_id.isdigit():
            got = await _issue_provider.get_issue(IssueId.github(run.repo, int(run.issue_id)))
            if isinstance(got, Ok):
                title, body = got.value.title, got.value.body
                prompt = (
                    f"Contexto: estamos trabalhando a issue #{run.issue_id} do repo {run.repo} "
                    f"(cwd {f'/work/{run.repo}'}).\nTítulo: {title}\nCorpo atual:\n{body}\n\n"
                    f"Mensagem do humano: {initial_prompt}"
                )
        # PERSONA de RESOLUÇÃO (trilha O): a needs-human não se implementa — se RESOLVE conversando.
        # O motor é PARCEIRO (decidir+documentar), não implementador: pode comentar/fechar a issue e
        # abrir follow-up VERIFICÁVEL (gh), mas NÃO encosta no irredutível (device físico).
        if run.agent == "resolve":
            prompt = _RESOLVE_PERSONA + "\n\n" + prompt

        async def _drive() -> None:
            try:
                if use_tmux:
                    from roboto.app.tmux_copilot import drive_session_tmux

                    await drive_session_tmux(
                        store, hub, run=run, chat_id=config.chat_id,
                        workdir=f"/work/{run.repo}", now=_now,
                        read_only=read_only, code_intel=config.code_intel,
                        initial_prompt=prompt,
                    )
                else:
                    from roboto.app.copilot import drive_session

                    await drive_session(
                        store, hub, run=run, chat_id=config.chat_id,
                        workdir=f"/work/{run.repo}", now=_now,
                        accounts=adapters.accounts,  # MESMA auth do motor (OAuth assinatura/ccr)
                        mcp_servers=mcp, initial_prompt=prompt,
                    )
            except Exception:  # noqa: BLE001 — task de fundo: loga e encerra limpo
                logger.exception("co-piloto: sessão viva run=%s terminou com erro", run.id)
            finally:
                hub.close(run.id)

        asyncio.create_task(_drive())
        return True

    # Jev (degrau-2) p/ o gate de decomponibilidade do breakdown (#355): átomo × épico no limite.
    # Sem Jev → o gate cai no determinístico (is_single_deliverable já pega o caso #486).
    console_decider: Decider | None = None
    if config.jev_model:
        from roboto.llm.jev import JevDecider

        console_decider = JevDecider(
            api_key=config.models.openrouter_api_key, model=config.jev_model
        )
    app = build_app(
        store, config=config, hub=hub, issue_source=_forge,
        gateway=adapters.gateway, decider=console_decider, start_session=start_live_session,
        live_models=live_models, live_accounts=live_accounts,
        live_secret_allowlist=live_secret_allowlist,
    )
    stop = asyncio.Event()

    async def _poll() -> None:
        await poll_tick(
            adapters.channel,
            store,
            repo=config.default_repo,
            gateway=adapters.gateway,
            transcriber=adapters.transcriber,
            now=_now,
            github=_issue_provider,  # habilita o comando "issues" (listar) no Telegram
            tenant=config.tenant,  # persiste o cursor do Telegram (não relê no restart)
            engine_scope=(config.engine == "claude_code"),
            forge=config.forge, forge_host=config.forge_host,  # URL de display por forge (Q6)
        )

    # preflight (K): valida pré-condições de infra antes de trabalhar — loga claro se faltar algo.
    import shutil

    from roboto.app.preflight import check as preflight_check

    _free_mb = shutil.disk_usage("/").free // (1024 * 1024)
    # HEALTH do chromium (pedido do dono): sobe o browser headless 1x no boot e confere que ele
    # RESPONDE — pega "libs faltando / binário ausente" ANTES do motor tentar reproduzir UI e
    # estourar no meio do run. Só com browser ligado. Em thread (launch bloqueante), best-effort.
    _browser_ok = await asyncio.to_thread(_probe_chromium) if config.browser else None
    # motor configurado precisa do SEU binário no PATH (claude_code→claude, etc.). Ausente = daemon
    # reivindicaria runs que nunca rodam → falha MUDA. Preflight detecta e os loops são GATEADOS.
    _ENG_BIN = {"claude_code": "claude", "codex": "codex", "aider": "aider"}
    _engine_bin = _ENG_BIN.get(config.engine, "")
    _engine_cli_ok = (shutil.which(_engine_bin) is not None) if _engine_bin else None
    _pf = preflight_check(
        env=os.environ,
        required_keys=("OPENROUTER_API_KEY",),
        workdir=f"/work/{config.default_repo}",
        min_disk_mb=500,
        disk_free_mb=_free_mb,
        browser_ok=_browser_ok,
        engine_name=config.engine,
        engine_cli_ok=_engine_cli_ok,
    )
    for _c in _pf.checks:
        print(f"[preflight] {'✓' if _c.ok else '✗'} {_c.name}: {_c.detail}")
    if not _pf.ok:
        print(f"[preflight] ⚠️ {len(_pf.failures)} pré-condição(ões) falhou(ram) — pode flailar.")
    if _engine_cli_ok is False:
        print(
            f"[preflight] ⛔ motor '{config.engine}' sem o CLI '{_engine_bin}': os laços que "
            "REIVINDICAM runs (impl/refine/scope/correct/revert/driver) NÃO vão subir — o cockpit "
            "sobe pra você ver o erro. Buildе a imagem com WITH_ENGINE=1."
        )

    import uvicorn  # import tardio: só o daemon precisa

    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=_PORT, log_level="info"))
    tasks = [
        server.serve(),
        run_periodic(_poll, 2.0, stop),
        run_periodic(lambda: publish_outbox(store, adapters.router, _now()), 1.0, stop),
        run_periodic(lambda: sweep(store, _now(), held=hub.live_ids()), 30.0, stop),
    ]

    # laço do motor de coding (D22/PoC N3), ligado por ROBOTO_ENGINE
    if config.engine == "stub":
        stub = StubEngine([])

        async def _run_stub() -> None:
            await process_run_tick(
                stub, store, tenant=config.tenant, chat_id=config.chat_id, now=_now
            )

        tasks.append(run_periodic(_run_stub, 5.0, stop))
    elif config.engine in ("claude_code", "codex", "aider"):
        from roboto.app.git_ops import SubprocessGit
        from roboto.app.pr_cycle import process_correct_tick, process_pr_run_tick
        from roboto.app.scope import process_scope_tick

        # motores CLI "simples" (Codex/Aider) vs. Claude Code. Codex/Aider são CodingEngine como o
        # Claude Code — os mesmos ticks os consomem; v1 deles não tem manager/aprovação-por-ação
        # (rodam full-auto, sem hook de permissão) → essas features ficam OFF.
        is_cli_simple = config.engine in ("codex", "aider")
        impl_engine: SwitchableEngine
        if is_cli_simple:
            cli_model = os.environ.get("ROBOTO_ENGINE_MODEL", "")
            refine_cli_model = config.refine_model or cli_model
            if config.engine == "codex":
                from roboto.engines.codex import CodexEngine

                # "conta,modelo" (ex.: "openai,gpt-5-codex"); openai_subscription usa o $CODEX_HOME.
                impl_engine = CodexEngine(model=cli_model, accounts=adapters.accounts)
                refiner_engine: SwitchableEngine = CodexEngine(
                    model=refine_cli_model, accounts=adapters.accounts
                )
            else:
                from roboto.engines.aider import AiderEngine

                # open-source: "openrouter,qwen/…" vira openrouter/qwen/… no litellm (mesmo LLM).
                impl_engine = AiderEngine(model=cli_model, accounts=adapters.accounts)
                refiner_engine = AiderEngine(
                    model=refine_cli_model, accounts=adapters.accounts
                )
            make_manager: Callable[[], CodingEngine] | None = None
        else:
            from roboto.engines.claude_code import ClaudeCodeEngine

            # imagem roda NÃO-root -> bypassPermissions (full-auto: git/pnpm/abrir PR).
            # code-intel (ide_cc) ligado por config -> navegação semântica, menos token (F).
            # impl NÃO recebe busca web (least-privilege, H) — só o refiner (abaixo).
            # impl/gerente ganham o Playwright (browser headless): sobem o serviço e navegam nele
            # p/ reproduzir/validar UI (header da câmera, e2e). Refino NÃO (least-privilege).
            mcp: dict[str, object] | None = build_mcp_servers(
                code_intel=config.code_intel, browser=config.browser
            )
            # Modelo FIXO (ccr→OpenRouter/Qwen): sem isto o CLI cai no default (claude-opus-*), que
            # o ccr não roteia → a query falha ("selected model may not exist"). O co-piloto já
            # fixava; o batch (impl/refino) precisa do mesmo pino.
            engine_model = os.environ.get("ROBOTO_ENGINE_MODEL", "qwen/qwen3-coder-next")
            impl_engine = ClaudeCodeEngine(
                model=engine_model, permission_mode="bypassPermissions", mcp_servers=mcp,
                max_turns=120,  # folga p/ motor verborrágico (devstral explora muito); #232
                max_resumes=2,  # ao bater o teto, RESUME e conclui (WIP no /work) em vez de FAILED
                max_thinking_tokens=int(os.environ.get("ROBOTO_THINKING_TOKENS", "0") or "0"),
                token_budget=int(os.environ.get("ROBOTO_TURN_TOKEN_BUDGET", "0") or "0"),
                max_buffer_size=int(
                    os.environ.get("ROBOTO_MAX_BUFFER_SIZE", str(10 * 1024 * 1024))
                ),
                max_tools=int(os.environ.get("ROBOTO_MAX_TOOLS", "80") or "80"),
                accounts=adapters.accounts,  # multi-provedor (O): assinatura/API direta por prefixo
            )
            # ESCADA worker→gerente→humano (#322): fábrica do motor-GERENTE (modelo FORTE) que o
            # pr_cycle chama ANTES de escalar pro humano quando o worker empaca. Só se setado.
            _manager_model = os.environ.get("ROBOTO_MANAGER_MODEL", "")

            def _make_manager() -> CodingEngine:
                return ClaudeCodeEngine(
                    model=_manager_model, permission_mode="bypassPermissions", mcp_servers=mcp,
                    max_turns=120, max_tools=120, max_buffer_size=10 * 1024 * 1024,
                    accounts=adapters.accounts,
                )

            make_manager = _make_manager if _manager_model else None
            # refiner read-only (least-privilege, H): nega mutação/shell por política determinista.
            from roboto.app.tool_policy import disallowed_tools_for

            refine_mcp = build_mcp_servers(code_intel=config.code_intel)
            refiner_engine = ClaudeCodeEngine(
                model=config.refine_model or engine_model,
                permission_mode="bypassPermissions",
                disallowed_tools=disallowed_tools_for("refine"),
                mcp_servers=refine_mcp,
                max_turns=60,
                accounts=adapters.accounts,
            )
        # liga os motores ao switcher (trilha I): troca de REFINE_MODEL/ROBOTO_ENGINE_MODEL na UI
        # chama engine.set_model() e vale do próximo run — sem restart.
        live_models.register_engine("impl", impl_engine)
        live_models.register_engine("refine", refiner_engine)
        # motores também são sinks de contas (hot-reload de credencial sem restart, trilha O)
        account_sinks.extend([impl_engine, refiner_engine])
        # provisiona o /work: a imagem do compose não tem o entrypoint do poc que clona o repo —
        # sem isto o ciclo do motor falha com "No such file or directory: /work/<repo>". Clona os
        # repos-alvo (idempotente) via GITHUB_API_TOKEN, com a identidade do fleet.
        from roboto.app.workspace import ensure_repo_cloned

        # transporte git SSH (#455 PART 2): se ROBOTO_GIT_TRANSPORT==ssh E há chave privada, escreve
        # a chave 0600 e seta o GIT_SSH_COMMAND no os.environ — como o clone/push rodam o git via
        # create_subprocess_exec SEM env= (herdam o os.environ), isto cobre AMBOS com zero threading
        # por-chamada. Transporte default (https/vazio) NÃO entra aqui → byte-idêntico a hoje.
        if config.git_transport == "ssh" and os.environ.get("ROBOTO_SSH_PRIVATE_KEY"):
            from roboto.app.ssh_key import git_ssh_command, materialize_key

            _ssh_dir = "/home/roboto/.ssh"
            _key_path = materialize_key(os.environ["ROBOTO_SSH_PRIVATE_KEY"], dir=_ssh_dir)
            # known_hosts GRAVÁVEL (accept-new precisa escrever a host key na 1ª conexão); fica no
            # mesmo dir 0700 da chave. NÃO logamos a chave, só que o transporte SSH está ativo.
            _known_hosts = os.path.join(_ssh_dir, "known_hosts")
            os.environ["GIT_SSH_COMMAND"] = git_ssh_command(_key_path, _known_hosts)
            logger.info("workspace: transporte git SSH ATIVO (deploy key em %s)", _key_path)

        # token do forge ATIVO p/ o transporte git (clone/push): GitLab usa o GITLAB_TOKEN, os
        # demais (github, default) usam o GITHUB_API_TOKEN. Default forge=github ⇒ token do GitHub,
        # inalterado. No SSH o token NÃO é usado p/ git (a auth é a chave), mas segue valendo p/ as
        # chamadas de API (GithubAppClient) — por isso o mantemos sempre.
        _clone_token = active_forge_token(config)
        # BOOTSTRAP poliglota (#455): o script lê os manifestos do repo-alvo e instala deps/tool-
        # chain por ecossistema (node/.nvmrc, python/uv, go.mod, Cargo.toml). Antes só no PoC → em
        # produção repo não-JS ficava sem deps e o CI local falhava. Disparado best-effort em
        # background após cada clone (não trava o boot).
        _bootstrap_script = os.path.join(os.getcwd(), "scripts", "bootstrap.sh")
        _has_bootstrap = os.path.isfile(_bootstrap_script)  # noqa: ASYNC240 — stat único no boot

        async def _run_bootstrap(wd: str) -> None:
            proc = await asyncio.create_subprocess_exec(
                "bash", _bootstrap_script, wd,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()

        for repo_alvo in sorted(config.repos):
            cloned = await ensure_repo_cloned(
                repo_alvo,
                token=_clone_token,
                forge=config.forge,
                host=config.forge_host,
                transport=config.git_transport,
            )
            if isinstance(cloned, Err):
                logger.warning("workspace: %s", cloned.error.message)
            else:
                logger.info("workspace: repo pronto em %s", cloned.value)
                if _has_bootstrap:  # deps poliglota em background (não trava o boot)
                    asyncio.create_task(_run_bootstrap(cloned.value))
                    logger.info("workspace: bootstrap poliglota disparado p/ %s", cloned.value)
        # reaper de worktree órfão (#368): no boot, recolhe os worktrees de runs terminais que
        # sobreviveram ao rebuild (volume /work persistente) — senão acumulam e prendem a branch
        # `roboto/run-<id>`, fazendo o `correct` colidir no checkout.
        _reaped = await process_worktree_reaper(
            store, tenant=config.tenant, repos=sorted(config.repos)
        )
        if _reaped:
            logger.info("worktree-reaper (boot): %s", _reaped)
        # reaper de clone principal órfão (#471): no boot, remove clones de repos que saíram de
        # config.repos — repos descomissionados deixavam o clone para sempre em /work.
        _removidos = await process_clone_reaper(
            store, tenant=config.tenant, repos=sorted(config.repos)
        )
        if _removidos:
            logger.info("clone-reaper (boot): %s", _removidos)
        # Jev (degrau-2): decide a CRITICIDADE da pesquisa web no refino (trilha I/#222). Vazio =
        # sem Jev → o gate cai no keyword determinístico (degrau-1). Isolado atrás da porta Decider.
        refine_decider: Decider | None = None
        if config.jev_model:
            from roboto.llm.jev import JevDecider

            refine_decider = JevDecider(
                api_key=config.models.openrouter_api_key, model=config.jev_model
            )

        # second brain (G/D32): grava o PERFIL do repo (como operar) no boot — o motor não começa
        # cru. Determinístico (lê package.json/workspace); o prompt de impl injeta direto. kind
        # "perfil" + unique_by_ref: é DERIVADO do código (cache regenerável), não decisão → só 1
        # vigente por repo (antes acumulava 1 cópia por subida — 55 no PoC).
        from roboto.app.repo_profile import build_repo_profile

        _profile = build_repo_profile(f"/work/{config.default_repo}")
        if _profile:
            await store.remember(
                config.tenant, _profile, kind="perfil", ref=config.default_repo,
                now=_now(), unique_by_ref=True,
            )

        async def _run_refine() -> None:
            # refino engine-scoped (Fatia 6/C): o motor LÊ o repo e propõe a issue (feed ao vivo)
            # régua de autonomia: SÓ no `free` um DoR validado aplica sozinho na issue; em `normal`
            # e `careful` fica PROPOSTA p/ OK humano (aplicar o refino na issue pede aprovação).
            # Alto risco (merge/delete) nunca é auto, em nível nenhum.
            _apply_dor = os.environ.get("ROBOTO_AUTONOMY", "free") == "free"
            await process_refine_tick(
                refiner_engine, store, _issue_provider,
                tenant=config.tenant, chat_id=config.chat_id, now=_now,
                tavily_key=config.tavily_api_key, gateway=adapters.gateway,
                decider=refine_decider, code_intel=config.code_intel,
                persona=config.refine_persona, auto_apply_dor=_apply_dor,
            )

        # gate por ação no loop (#271, opt-in via ROBOTO_APPROVAL=1). Default OFF → fluxo autônomo
        # intacto. Nível FREE = só irreversível/high-risk pede humano (ROBOTO_AUTONOMY troca).
        from roboto.app.policy import policy_from_autonomy

        # codex v1 não tem gate por ação no caminho `exec` → approval só no Claude Code.
        _approval_raw = os.environ.get("ROBOTO_APPROVAL", "") in ("1", "true", "yes")
        _approval_on = _approval_raw and not is_cli_simple
        _autonomy = os.environ.get("ROBOTO_AUTONOMY", "free")
        _approval_policy = policy_from_autonomy(_autonomy) if _approval_on else None

        async def _oauth_post(
            url: str, payload: dict[str, object]
        ) -> tuple[int, dict[str, object]]:
            import httpx

            from roboto.app.token_sync import CLI_USER_AGENT

            async with httpx.AsyncClient(timeout=30.0) as c:
                # User-Agent de CLI legítimo: sem ele o endpoint OAuth dá 429 e o refresh falhava
                # calado → token virava "revoked". (#455)
                r = await c.post(url, json=payload, headers={"User-Agent": CLI_USER_AGENT})
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                return r.status_code, body if isinstance(body, dict) else {}

        async def _sync_sub_token(margin_ms: int, reason: str) -> None:
            # Núcleo comum do auto-refresh da assinatura (tick + pré-spawn). engine_subscription()
            # None (sem conta de assinatura) → no-op. Ver [[token_sync]].
            from roboto.app.token_sync import (
                DEFAULT_CREDENTIALS_PATH,
                OAUTH_CLIENT_ID,
                OAUTH_TOKEN_URL,
                Credentials,
                sync_subscription_token,
            )

            acc = live_accounts.engine_subscription()
            if acc is None:
                return

            async def _save_access(t: str) -> object:
                # back-comp / sem rotação: só o access renovado (host já tinha refresh próprio)
                return await live_accounts.save(
                    {"id": acc.id, "kind": acc.kind.value, "oauth_token": t}
                )

            async def _save_full(c: Credentials) -> object:
                # #455: grava o TRIO renovado de volta na conta (access + refresh rotacionado + novo
                # expires) — o motor lê o oauth_token por-run; sem isto o laço de 401/~8h reabria.
                return await live_accounts.save({
                    "id": acc.id,
                    "kind": acc.kind.value,
                    "oauth_token": c.access_token,
                    "refresh_token": c.refresh_token,
                    "expires_at_ms": str(c.expires_at_ms),
                })

            await sync_subscription_token(
                seed_token=acc.oauth_token,
                seed_refresh=acc.refresh_token,  # #455: base de refresh vinda da CONTA (sem host)
                seed_expires_at_ms=acc.expires_at_ms,
                save_token=_save_access,
                save_credentials=_save_full,
                post=_oauth_post,
                now_ms=int(_now().timestamp() * 1000),
                host_path=os.environ.get(
                    "ROBOTO_CLAUDE_CREDENTIALS_FILE", DEFAULT_CREDENTIALS_PATH
                ),
                cache_path=os.environ.get(
                    "ROBOTO_CLAUDE_TOKEN_CACHE", "/work/.roboto-oauth-cache.json"
                ),
                margin_ms=margin_ms,
                token_url=os.environ.get("ROBOTO_OAUTH_TOKEN_URL") or OAUTH_TOKEN_URL,
                client_id=os.environ.get("ROBOTO_OAUTH_CLIENT_ID") or OAUTH_CLIENT_ID,
                on_refresh=lambda: logger.info("token-sync: token RENOVADO (%s)", reason),
            )

        async def _ensure_engine_token_fresh() -> None:
            # PRÉ-SPAWN (anti-401-mid-run): antes de despachar um impl, garante que a conta tem um
            # token com TTL suficiente p/ o run INTEIRO. Sem isto, run longo (ex.: #312, ~45min)
            # estoura o token no meio e morre com 401 — o motor lê o token 1x no spawn e o tick de
            # 90s só serve runs NOVOS. Margem = ROBOTO_TOKEN_SPAWN_MARGIN_MS (default 60min).
            margin = int(os.environ.get("ROBOTO_TOKEN_SPAWN_MARGIN_MS", "") or 60 * 60 * 1000)
            await _sync_sub_token(margin, "pré-spawn")

        def _wip_now() -> int:
            # paralelismo (WIP, J) LIVE: relê do env POR-TICK (o /wip atualiza o os.environ) — senão
            # o cap ficava preso no valor do boot e mudar no cockpit só valia após restart (igual à
            # autonomia, que já relê). Robusto a env sujo (não-dígito → cai no valor do boot).
            raw = os.environ.get("ROBOTO_WIP_LIMIT", "")
            return int(raw) if raw.isdigit() else config.wip_limit

        async def _run_impl() -> None:
            # ciclo completo: motor->git->PR->review(≠autor)->correção. Merge = gate humano (D7).
            await process_pr_run_tick(
                impl_engine,
                adapters.gateway,
                _forge,
                store,
                tenant=config.tenant,
                workdir_root="/work",
                reviewer="review",
                git_factory=lambda ws: SubprocessGit(ws),
                now=_now,
                base=config.base_branch,
                wip_limit=_wip_now(),  # backpressure (J) — LIVE (relê por-tick; /wip vale na hora)
                self_assign_login=config.bot_login,  # self-assign ao assumir (#150)
                persona=config.impl_persona,  # âncora de papel (A/B atrás de flag)
                decider=refine_decider,  # Jev degrau-2 do tier (#242); None = só determinístico
                hub=hub if _approval_on else None,  # gate por ação (#271)
                approval_policy=_approval_policy,
                make_manager=make_manager,  # escada worker→gerente→humano (fatia 1, #322)
                github_token=config.github.api_token,  # worktree isolado por-run (anti-contenção)
                repo_bases=config.repo_bases,  # base POR-REPO (#331)
                repo_models=config.repo_models,  # modelo do motor POR-REPO (#331 p2)
                repo_personas=config.repo_personas,  # persona do impl POR-REPO (#331 p2)
                ensure_token_fresh=_ensure_engine_token_fresh,  # anti-401-mid-run (pré-spawn, O)
                forge=config.forge, forge_host=config.forge_host,  # URL de display por forge (Q6)
                secret_allowlist=live_secret_allowlist,  # allowlist humana do secret-scan (H, #455)
            )

        async def _run_scope() -> None:
            # motor escaneia o repo (leitura) e monta a issue -> proposta no Telegram (G/F/I)
            await process_scope_tick(
                impl_engine, store, tenant=config.tenant, workdir_root="/work", now=_now
            )

        async def _close_merged() -> None:
            # Sem webhook local: nada avisa que o PR foi mergeado/fechado, então o run fica preso
            # em VERIFYING (ATIVO → segura lock/WIP). Reconcilia contra o PR real: mergeado → DONE,
            # fechado-sem-merge → ABANDONED. Cobre impl (execution_pr) E correct (issue_id = PR).
            from roboto.app.reconcile import reconcile_verifying

            await reconcile_verifying(
                store, _pr_provider, _issue_provider, tenant=config.tenant, now=_now()
            )

        async def _run_correct() -> None:
            # B: corrige um PR já aberto conforme o review (no branch do PR). reviewer≠autor.
            await process_correct_tick(
                impl_engine, adapters.gateway, _forge, store,
                tenant=config.tenant, workdir_root="/work", reviewer="review",
                git_factory=lambda ws: SubprocessGit(ws), now=_now, base=config.base_branch,
                repo_bases=config.repo_bases,  # base POR-REPO (#331)
                secret_allowlist=live_secret_allowlist,  # allowlist humana do secret-scan (H, #455)
            )

        async def _run_revert() -> None:
            # H: recuperação git-first — reverte o PR da execução e reabre a issue (merge humano).
            from roboto.app.revert import process_revert_tick

            await process_revert_tick(
                _forge, store,
                tenant=config.tenant, workdir_root="/work",
                git_factory=lambda ws: SubprocessGit(ws), now=_now, base=config.base_branch,
                repo_bases=config.repo_bases,  # base POR-REPO (#331)
                forge=config.forge, forge_host=config.forge_host,  # URL de display por forge (Q6)
            )

        # gatilho por POLLING (#166): sem webhook, o daemon detecta PR estabilizado (debounce) e
        # enfileira um `correct` (re-review → corrige/avisa). Debounce via env (default 30 min).
        from roboto.app.pr_poll import process_pr_poll_tick

        poll_repos = sorted(config.repos) or [config.default_repo]
        poll_debounce = int(os.environ.get("ROBOTO_PR_POLL_DEBOUNCE", "1800"))

        _max_correct = int(os.environ.get("ROBOTO_MAX_CORRECT_ATTEMPTS", "3") or "3")

        async def _run_pr_poll() -> None:
            await process_pr_poll_tick(
                _pr_provider, store, tenant=config.tenant, repos=poll_repos,
                now=_now, debounce_seconds=poll_debounce, max_correct=_max_correct,
                resolve_conflicts=_auto_merge_on,  # resolver conflito usa o motor (= auto-merge)
                trigger_label=config.trigger_label,  # #484: gated não toca PR de terceiro
            )

        from roboto.app.automerge import process_automerge_tick
        from roboto.app.conflict_resolve import process_conflict_tick

        _auto_merge_on = os.environ.get("ROBOTO_AUTO_MERGE", "0") in ("1", "true", "yes")

        async def _enqueue_conflict(repo: str, number: int) -> bool:
            # Nível 2 (#376/#382): enfileira o conflict run SE não há um ATIVO p/ este PR (igual ao
            # correct_pr_action). Key única (timestamp) — re-dispara depois do anterior terminar
            # (o dedup por-dia barrava o 2º conflito do mesmo PR no mesmo dia). Retorna True =
            # resolução pendente/em-curso (o laço de auto-merge não conta falha enquanto isso).
            active = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
            for r in await store.list_runs(config.tenant, 100):
                if (
                    r.agent == "conflict" and r.repo == repo
                    and r.issue_id == str(number) and r.state in active
                ):
                    return True  # já tem resolução em curso — não duplica, segue pendente
            ev = GithubEvent(
                tenant=config.tenant, repo=repo, issue_id=str(number), agent="conflict",
                idempotency_key=f"conflict:{repo}:{number}:{_now().isoformat()}",
            )
            await store.insert_run_if_absent(ev, _now())
            return True

        async def _notify_escalate(repo: str, number: int, tries: int) -> None:
            # Escalada do auto-merge (#384/#386): avisa o humano por DOIS canais — (1) um alerta NO
            # THREAD do cockpit (session_event author="alert" → render em vermelho, chama atenção) e
            # (2) Telegram, se houver chat_id. Pendura no run mais recente do PR. Best-effort.
            runs = await store.list_runs(config.tenant, 100, q=str(number))
            run_pr = next((r for r in runs if r.repo == repo and r.issue_id == str(number)), None)
            if run_pr is None:
                return
            url = pr_url(config.forge, repo, number, host=config.forge_host)
            texto = f"⚠️ auto-merge do PR #{number} falhou {tries}x — precisa de merge manual. {url}"
            await store.append_session_event(  # aparece no thread do cockpit, estilo ALERTA
                config.tenant, run_pr.id, "message", _now(), text=texto, author="alert"
            )
            if config.chat_id:
                await store.enqueue_effect(
                    config.tenant, run_pr.id, "telegram_notify",
                    {"chat_id": config.chat_id, "text": texto},
                    f"automerge-escalate:{repo}:{number}:{tries}", _now(),
                )

        async def _run_automerge() -> None:
            # auto-merge RESILIENTE (#370): mergeia PR aprovado quando ficar CLEAN, re-tenta e
            # escala após N. Conflito → motor (Nível 2, #376). Escalada → notifica o humano (#384).
            await process_automerge_tick(
                _pr_provider, store, tenant=config.tenant, repos=poll_repos,
                enabled=_auto_merge_on, on_conflict=_enqueue_conflict, on_escalate=_notify_escalate,
            )

        async def _run_conflict() -> None:
            # Nível 2 (#376): o motor resolve o conflito de conteúdo na branch do PR; vai pro review
            # (nunca auto-merge cego). Usa o motor de IMPL (edita código).
            await process_conflict_tick(
                _forge, store, impl_engine, tenant=config.tenant, workdir_root="/work",
                chat_id=config.chat_id, base=config.base_branch, repo_bases=config.repo_bases,
            )

        # projeção do estado da issue -> label `estado:*` no GitHub (#161). Estado canônico = run
        # mais recente da issue; GitHub é adapter. `_label_seen` deduplica por processo.
        from roboto.app.issue_state import project_issue_labels_tick

        # portas Trilha P/Q: issue (status/grafo/second brain) e PR/CI (code forge, §8.7). Os ticks
        # falam com as PORTAS, não com o client direto; o adapter traduz p/ GitHub/GitLab. O
        # `_issue_provider` e o `_forge` já foram criados no topo (o `_poll`/console os usam); aqui
        # só o `_pr_provider` (code forge puro) que vive no bloco do motor. Trilha Q (#456): o forge
        # é selecionável (`config.forge`) — default github = EXATAMENTE o GithubPrProvider de hoje.
        _pr_provider = build_pr_provider(
            config.forge, github_client=adapters.github, gitlab=_gitlab_cfg
        )
        _label_seen: dict[tuple[str, str], str] = {}

        async def _run_labels() -> None:
            await project_issue_labels_tick(
                _issue_provider, store, tenant=config.tenant, now=_now, seen=_label_seen
            )

        # gatilho por comentário `@potter <comando>` (#166): polling, anti-loop por marcador.
        from roboto.app.comment_poll import process_comment_poll_tick

        async def _run_comments() -> None:
            await process_comment_poll_tick(
                _issue_provider, store, tenant=config.tenant, repos=poll_repos, now=_now,
                trigger_label=config.trigger_label,  # #484: gated só obedece @potter se labelada
            )

        # AUTO-ADVANCE do épico (régua de autonomia): no free/normal o driver vira TICK — move cada
        # filha refine→impl conforme fica pronta, com teto de budget do épico + WIP. No careful fica
        # só no ▶ manual. Merge sempre humano. O harness chama o próximo passo sozinho.
        _epic_budget = float(os.environ.get("ROBOTO_EPIC_BUDGET_USD", "0") or "0")

        async def _run_driver() -> None:
            # lê a autonomia POR-TICK do os.environ (o switch ao vivo via /autonomy a atualiza) —
            # senão o nível ficava preso no valor do boot e ligar `free` no cockpit não valia p/ o
            # driver (igual ao gate de refino em _run_refine, que já relê por-tick).
            _autonomy_now = os.environ.get("ROBOTO_AUTONOMY", "free")
            await process_driver_tick(
                store, _issue_provider, tenant=config.tenant, repos=poll_repos, now=_now,
                budget_usd=_epic_budget, wip_limit=_wip_now(), autonomy=_autonomy_now,
                trigger_label=config.trigger_label,  # #484: gated só avança filhas com a label
            )

        async def _run_budget_guard() -> None:
            # KILL-SWITCH de budget (anti-burn): gasto do MÊS >= teto → PAUSA o fleet (autonomia →
            # careful, sem novos despachos). Live-config via ROBOTO_BUDGET_USD (0 = sem teto). O
            # humano religa (free/normal) quando renovar o teto. Era o que faltava p/ não torrar sem
            # trava. Lê o teto por-tick (configurável no cockpit).
            from roboto.app.budget import assess as _assess_budget

            cap = float(os.environ.get("ROBOTO_BUDGET_USD", "0") or "0")
            if cap <= 0:
                return
            month0 = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            spent = await store.spend_since(config.tenant, month0)
            if _assess_budget(spent, cap).over and os.environ.get("ROBOTO_AUTONOMY") != "careful":
                os.environ["ROBOTO_AUTONOMY"] = "careful"
                await store.set_app_config({"ROBOTO_AUTONOMY": "careful"}, _now())
                logger.warning(
                    "budget: gasto US$%.2f >= teto US$%.2f — PAUSEI o fleet (careful)", spent, cap
                )

        async def _run_token_sync() -> None:
            # AUTO-REFRESH do token de assinatura, SEM restart (tick de 90s). Dois caminhos
            # (ver [[token_sync]]): (1) HOST renova o credentials.json montado; (2) se o host dorme,
            # o CONTAINER renova via refreshToken e persiste no cache. A orquestração mora em
            # `sync_subscription_token`; aqui é só o tick com a margem padrão (20min). O PRÉ-SPAWN
            # (`_ensure_engine_token_fresh`) usa a MESMA função com margem de run inteiro.
            from roboto.app.token_sync import REFRESH_MARGIN_MS

            await _sync_sub_token(REFRESH_MARGIN_MS, "tick")

        async def _run_stall_watchdog() -> None:
            # WATCHDOG de run zumbi: o idle-timeout vive DENTRO do motor; se o processo morre
            # calado, ninguém marca o run → fica RUNNING pra sempre (foi o #468/run 176). Aqui, do
            # lado do daemon: run RUNNING mudo há > zombie_timeout → FAILED + GRAVA o motivo.
            idle = int(os.environ.get("ROBOTO_ENGINE_IDLE_TIMEOUT", "300") or "300")
            zt = int(os.environ.get("ROBOTO_ZOMBIE_TIMEOUT", "0") or "0") or max(900, idle * 3)

            async def _delivered(r: Run) -> bool:
                # ENTREGUE (#485): o run mudo já abriu o PR da sua branch? Se sim, NÃO é zumbi — o
                # watchdog marca DONE em vez de re-tentar e falhar (apesar do PR existir).
                got = await _pr_provider.find_open_pr(r.repo, f"roboto/run-{r.id}")
                return isinstance(got, Ok) and got.value is not None

            await process_stall_watchdog(
                store, tenant=config.tenant, now=_now(), zombie_timeout_s=float(zt),
                is_live=lambda rid: hub.get(rid) is not None, verbose=config.verbose,
                delivered=_delivered,
            )

        async def _run_worktree_reaper() -> None:
            # REAPER de worktree órfão (#368): recolhe o worktree de runs terminais que vazaram
            # (processo morto no rebuild/kill, volume /work persistente). Senão prendem a branch
            # `roboto/run-<id>` e o `correct` colide no checkout. Determinístico; best-effort.
            await process_worktree_reaper(
                store, tenant=config.tenant, repos=sorted(config.repos)
            )

        async def _run_clone_reaper() -> None:
            # REAPER de clone principal órfão (#471): remove clones de repos que saíram de
            # config.repos — repos descomissionados deixavam o clone para sempre em /work.
            await process_clone_reaper(
                store, tenant=config.tenant, repos=sorted(config.repos)
            )

        async def _run_hygiene() -> None:
            # AGENTE DE HIGIENE periódico (#472): monitora o disco e, SÓ quando aperta (≥ GC_PCT),
            # roda o GC do docker + o reaper de worktrees velhos — DETERMINÍSTICO (limiar, nunca
            # LLM) e AUDITADO (grava o 'última limpeza' no app_config p/ o cockpit mostrar). Barato
            # no caso comum (uma leitura de disco). Docker/disco ausente → no-op (não derruba o
            # daemon). Limiares vêm da config viva; o tick orquestra as OPERAÇÕES já existentes.
            await process_hygiene_tick(
                store, tenant=config.tenant, now=_now,
                gc_pct=config.disk_gc_pct, cache_cap_gb=config.build_cache_cap_gb,
                worktree_max_age_days=config.worktree_max_age_days, workdir_root="/work",
            )

        async def _run_update_check() -> None:
            # auto-update (ADR-0002, #501): detecta release nova no canal e PROPÕE no cockpit —
            # NUNCA aplica (o swap, com aprovação humana, é a #502). Rede ausente → no-op barato.
            from roboto import __version__

            await process_update_check_tick(
                store, now=_now,
                versao_atual=__version__,
                canal=config.release_channel,
                releases_reader=lambda: fetch_releases(
                    config.release_repo, config.github.api_token
                ),
            )

        async def _run_update_apply() -> None:
            # auto-update (ADR-0002, #502): consome UPDATE_APPROVED, DRENA (espera o WIP terminar) e
            # lança o updater-sidecar via docker.sock. Sem aprovação → no-op; sem config de deploy
            # → status 'blocked' (não lança sidecar quebrado). O swap/rollback roda no sidecar.
            from roboto.app.service_provision import _docker
            from roboto.app.updater import process_update_apply_tick

            await process_update_apply_tick(
                store, tenant=config.tenant, now=_now, docker=_docker,
                current_digest=os.environ.get("ROBOTO_IMAGE_DIGEST", ""),
                image_repo=os.environ.get("ROBOTO_IMAGE_REPO", "ghcr.io/centuryboys/roboto"),
                container_name=os.environ.get("ROBOTO_CONTAINER_NAME", ""),
                compose_project=os.environ.get("ROBOTO_COMPOSE_PROJECT", ""),
                health_url=os.environ.get("ROBOTO_HEALTH_URL", "http://localhost:8080/healthz"),
            )

        async def _run_graph_doctor() -> None:
            # médico do grafo: destrava `status:blocked` obsoleto, re-ancora órfão de épico
            # fechado e limpa `status:failed` espúrio → cura a cadeia sozinho. RODA ANTES do
            # driver (próximo tick já vê a issue destravada).
            from roboto.app.graph_doctor import process_graph_doctor_tick

            curados = await process_graph_doctor_tick(
                _issue_provider, repos=poll_repos, now=_now, store=store, tenant=config.tenant
            )
            if curados:
                logger.info("graph-doctor: curei %s", curados)

        async def _run_fleet_health() -> None:
            # saúde da frota (#476): tick DETERMINÍSTICO — lê o estado e LOGA o resumo (runs
            # parados/zumbis, precisam de humano, falhas por categoria). NÃO altera nada (correção
            # é dos donos atuais). O /overview expõe o mesmo relatório pro cockpit.
            from roboto.app.fleet_health import collect_health_report, format_health_summary

            report = await collect_health_report(store, config.tenant, _now())
            if not report.saudavel or report.falhas_por_categoria:
                logger.info("%s", format_health_summary(report))

        # LAÇO DE POST-MORTEM (#477): fecha o laço falha→análise→tarefa. Agrega as dead-letters por
        # assinatura (regex determinística, sem LLM) e abre UMA issue de harness (idempotente) +
        # grava MemoryFact p/ cada assinatura recorrente (>= limiar) na janela. A issue nasce no
        # repo do fleet (default_repo). Intervalo folgado (janela de dias; idempotente por título).
        _pm_janela = int(os.environ.get("ROBOTO_POSTMORTEM_WINDOW_DAYS", "7") or "7")
        _pm_limiar = int(os.environ.get("ROBOTO_POSTMORTEM_MIN", "3") or "3")
        _pm_interval = float(os.environ.get("ROBOTO_POSTMORTEM_INTERVAL", "3600") or "3600")
        _pm_repo = config.default_repo or (sorted(config.repos)[0] if config.repos else "")

        async def _run_postmortem() -> None:
            if not _pm_repo:
                return  # sem repo-alvo p/ abrir a issue de harness → no-op
            await process_postmortem_tick(
                store, _issue_provider, tenant=config.tenant, repo=_pm_repo, now=_now(),
                janela_dias=_pm_janela, limiar_minimo=_pm_limiar,
            )

        # AUDITORIA DE DOC (Tier 2 da skill demote-docs): varre os docs canônicos do repo-alvo por
        # prosa TRANSITÓRIA (regex calibradas, sem LLM) e rascunha UMA issue de demote (idempotente)
        # se algum doc passa do limiar. Corta o imposto de contexto que o fleet paga lendo docs
        # poluídos. Intervalo folgado (doc muda devagar). ROBOTO_DOC_AUDIT=0 desliga.
        _da_on = os.environ.get("ROBOTO_DOC_AUDIT", "1") not in ("0", "off", "false", "no")
        _da_limiar = int(os.environ.get("ROBOTO_DOC_AUDIT_MIN", "3") or "3")
        _da_interval = float(os.environ.get("ROBOTO_DOC_AUDIT_INTERVAL", "21600") or "21600")

        async def _run_doc_audit() -> None:
            if not _da_on or not _pm_repo:
                return
            await process_doc_audit_tick(
                store, _issue_provider, tenant=config.tenant, repo=_pm_repo,
                workdir=f"/work/{_pm_repo}", now=_now(), limiar=_da_limiar,
            )

        # autoclose: completo+0 lacunas → fecha o épico; lacuna → abre follow-up. DEFAULT OFF
        # (opt-in): criar issue nova = ação de escopo. Mesmo ligado, o circuit-breaker (max_fu)
        # para após N e escala pro humano. O veredito agora vem do MOTOR LENDO O CÓDIGO (não do
        # juiz cego que só lia títulos e loopava #77).
        _epic_autoclose = os.environ.get("ROBOTO_EPIC_AUTOCLOSE", "0") in ("1", "true", "yes")
        _epic_max_fu = int(os.environ.get("ROBOTO_EPIC_MAX_FOLLOWUPS", "2") or "2")

        async def _run_epic_closing() -> None:
            # TRIGGER (determinístico): épico cujas filhas TODAS fecharam → ENFILEIRA um run
            # `epic-review` (o motor lê o código e dá o veredito). Circuit-breaker escala no teto.
            from roboto.app.epic_closing import process_epic_closing_tick

            acoes = await process_epic_closing_tick(
                _issue_provider, store, tenant=config.tenant, repos=poll_repos, now=_now(),
                autoclose=_epic_autoclose, max_followups=_epic_max_fu,
            )
            if acoes:
                logger.info("epic-closing (trigger): %s", acoes)

        async def _run_epic_review() -> None:
            # PROCESSOR engine-scoped: claima um `epic-review` e roda o motor LENDO O CÓDIGO do repo
            # p/ dar o veredito de fechamento (fim do juiz cego). Usa o motor de refino (read-only).
            from roboto.app.loops import process_epic_review_tick

            await process_epic_review_tick(
                refiner_engine, store, _issue_provider,
                tenant=config.tenant, chat_id=config.chat_id, now=_now,
                autoclose=_epic_autoclose, max_followups=_epic_max_fu,
                base=config.base_branch, repo_bases=config.repo_bases,
            )

        async def _run_retention() -> None:
            # RETENÇÃO (decisão do dono): poda o TEXTO dos session_event antigos de issues FECHADAS
            # (o trabalho já virou PR/commit). Issue aberta / evento recente fica. Lê a janela
            # por-tick (ROBOTO_RETENTION_DAYS, default 30; 0=off). Determinístico, best-effort.
            if adapters.github is None:
                return
            from roboto.app.retention import process_retention_tick

            _days = int(os.environ.get("ROBOTO_RETENTION_DAYS", "30") or "30")
            acoes = await process_retention_tick(
                _issue_provider, store, tenant=config.tenant, repos=poll_repos,
                now=_now(), retention_days=_days,
            )
            if acoes:
                total = sum(n for _r, _i, n in acoes)
                logger.info("retention: podei %s evento(s) de %s issue(s)", total, len(acoes))

        async def _run_tree_snapshot() -> None:
            # SNAPSHOT do mapa de issues (#389): recomputa o tree (bate no GitHub) e guarda no cache
            # em memória. O endpoint /issues/tree só LÊ o snapshot → a Frota (rail) e o Mapa saem
            # instantâneos, sem esperar o GitHub nem martelá-lo a cada poll de 4s.
            if adapters.github is None:
                return
            from roboto.app.issue_tree_cache import compute_tree_payload, tree_cache

            for repo_alvo in poll_repos:
                try:
                    payload = await compute_tree_payload(_issue_provider, repo_alvo, limit=100)
                    tree_cache().set(repo_alvo, payload)
                except Exception as exc:  # noqa: BLE001 — best-effort; mantém o snapshot anterior
                    logger.warning("tree-snapshot: %s falhou: %s", repo_alvo, exc)

        # loops que REIVINDICAM e dirigem o motor: só sobem se o CLI do motor existe. Sem isso o
        # daemon pegava runs que estouravam ImportError mudo, presos em RUNNING pra sempre (#363).
        if _engine_cli_ok is not False:
            tasks.append(run_periodic(_run_impl, 5.0, stop))
            tasks.append(run_periodic(_run_scope, 5.0, stop))
            tasks.append(run_periodic(_run_refine, 5.0, stop))
            tasks.append(run_periodic(_run_correct, 5.0, stop))
            tasks.append(run_periodic(_run_revert, 5.0, stop))
            tasks.append(run_periodic(_run_driver, 60.0, stop))  # auto-advance do épico
            tasks.append(run_periodic(_run_epic_review, 10.0, stop))  # review lê o CÓDIGO
        tasks.append(run_periodic(_run_pr_poll, 60.0, stop))
        if _auto_merge_on:
            tasks.append(run_periodic(_run_automerge, 90.0, stop))  # merge resiliente (#370)
            if _engine_cli_ok is not False:  # resolver conflito precisa do motor
                tasks.append(run_periodic(_run_conflict, 30.0, stop))  # motor resolve conflito
        tasks.append(run_periodic(_run_comments, 30.0, stop))
        tasks.append(run_periodic(_run_labels, 20.0, stop))
        tasks.append(run_periodic(_close_merged, 15.0, stop))
        tasks.append(run_periodic(_run_graph_doctor, 90.0, stop))  # cura stale blocks (grafo)
        tasks.append(run_periodic(_run_fleet_health, 120.0, stop))  # saúde da frota #476 (lê+loga)
        tasks.append(run_periodic(_run_postmortem, _pm_interval, stop))  # post-mortem #477
        tasks.append(run_periodic(_run_doc_audit, _da_interval, stop))  # doc-audit (demote-docs T2)
        tasks.append(run_periodic(_run_epic_closing, 300.0, stop))  # parecer de fechamento de épico
        tasks.append(run_periodic(_run_budget_guard, 120.0, stop))  # kill-switch budget (anti-burn)
        tasks.append(run_periodic(_run_token_sync, 90.0, stop))  # auto-refresh token assinatura (O)
        tasks.append(run_periodic(_run_stall_watchdog, 60.0, stop))  # mata run zumbi + grava motivo
        tasks.append(run_periodic(_run_worktree_reaper, 300.0, stop))  # recolhe worktree órfão
        tasks.append(run_periodic(_run_clone_reaper, 300.0, stop))  # remove clone órfão (#471)
        _hygiene_s = float(os.environ.get("ROBOTO_HYGIENE_INTERVAL_S", "1800") or "1800")
        tasks.append(run_periodic(_run_hygiene, _hygiene_s, stop))  # higiene por limiar (#472)
        _update_s = float(config.update_check_interval_s)
        tasks.append(run_periodic(_run_update_check, _update_s, stop))  # auto-update (#501): propõe
        tasks.append(run_periodic(_run_update_apply, 60.0, stop))  # auto-update (#502): drena+swap
        tasks.append(run_periodic(_run_tree_snapshot, 30.0, stop))  # snapshot do mapa (#389)
        tasks.append(run_periodic(_run_retention, 21600.0, stop))  # poda texto de fechada (6h)

    # watchdog do event-loop: se o loop CONGELAR (chamada síncrona bloqueante → cockpit cai, laços
    # param), dumpa o stack de todas as threads pro log — pra achar a linha exata do hang (o freeze
    # que derrubou o servidor). Configurável; thread separada acorda mesmo com o loop travado.
    from roboto.app.loop_watchdog import LoopWatchdog

    _stall = float(os.environ.get("ROBOTO_LOOP_STALL_SECONDS", "20") or "20")
    watchdog = LoopWatchdog(stall_seconds=_stall)
    watchdog.start()
    try:
        await asyncio.gather(*tasks)
    finally:
        watchdog.stop()


async def _run_setup(store: Store, bootstrap: dict[str, str]) -> None:
    """Serve o cockpit em modo setup até a config ficar completa (reload_event)."""
    import uvicorn

    reload_event = asyncio.Event()
    app = build_setup_app(
        store,
        token=bootstrap.get("CONSOLE_TOKEN", ""),
        bootstrap=bootstrap,
        reload_event=reload_event,
        now=_now,
    )
    if not bootstrap.get("CONSOLE_TOKEN"):
        print("AVISO: CONSOLE_TOKEN ausente — a tela de setup não poderá salvar. Defina-o no env.")
    print(f"modo setup: abra http://<host>:{_PORT} e configure (precisa do CONSOLE_TOKEN).")
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=_PORT, log_level="info"))

    async def _watch() -> None:
        await reload_event.wait()
        server.should_exit = True  # config salva -> encerra o setup; o main recarrega

    await asyncio.gather(server.serve(), _watch())


async def main() -> int:
    env = os.environ
    database_url = env.get("DATABASE_URL")
    if not database_url:
        print("config inválida: defina DATABASE_URL (bootstrap)")
        return 1

    # cifra opt-in dos segredos no app_config (RNF3): ROBOTO_SECRET_KEY é a chave-MESTRA, lida só do
    # ambiente — NUNCA em SETTABLE_KEYS, nunca persistida no banco que ela protege. Ausente/vazia →
    # cipher None → app_config em claro (byte-idêntico a hoje). O store cifra/decifra no chokepoint.
    cipher = ConfigCipher.from_env(env)
    store = await PostgresStore.connect(database_url, cipher=cipher)
    try:
        # migrations pendentes no boot (#276): o initdb só roda no 1º boot do volume; migration nova
        # num banco existente não se aplica sozinha. Idempotente (IF NOT EXISTS).
        applied = await store.migrate()
        print(f"[migrations] {len(applied)} aplicada(s)" + (f": {applied}" if applied else ""))
        # hook anti-co-author (#279): barra `Co-Authored-By: Claude`/rodapé de ferramenta em TODO
        # commit (determinístico; pega o trailer manual do modelo — includeCoAuthoredBy não basta).
        from roboto.app.commit_hygiene import install_hook

        print(f"[commit-hook] anti-co-author em {install_hook()}")
        # semeia o .env no banco (origem env vira registro; o banco é a fonte única — trilha O)
        seed = settable_from_env(env)
        if seed:
            await store.set_app_config(seed, _now())
        bootstrap = {k: env[k] for k in BOOTSTRAP_KEYS if env.get(k)}

        while True:
            stored = await store.get_app_config()
            # bootstrap (DATABASE_URL/CONSOLE_TOKEN) sobre o banco (fonte única da config)
            loaded = load_config({**stored, **bootstrap})
            if isinstance(loaded, Err):
                print(f"modo setup: {loaded.error.message}")
                await _run_setup(store, bootstrap)
                continue  # config salva pela tela -> recarrega e reavalia
            # config vive no banco (trilha O): aplica no os.environ TODAS as chaves salvas — vários
            # laços leem direto de lá (ROBOTO_ENGINE_MODEL/STRONG_MODEL no pr_cycle/runtime,
            # ROBOTO_AUTONOMY no driver/refino, ROBOTO_FORTE_* etc). Sem isso o `os.environ.get()`
            # caía no DEFAULT e o prefixo da conta de assinatura (ex.: `xama,`) NUNCA chegava no
            # engine → sem auth. `stored` são só SETTABLE_KEYS (nenhuma bootstrap), então é seguro.
            for env_key, env_val in stored.items():
                if env_val:
                    os.environ[env_key] = env_val
            await _run_daemon(loaded.value, store)
            return 0
    finally:
        await store.close()
