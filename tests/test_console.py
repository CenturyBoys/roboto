"""Console web (D25) via httpx.ASGITransport — auth, isolamento por empresa, views e ações."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from roboto.app.loops import process_refine_tick
from roboto.app.session_hub import SessionHub
from roboto.engines.port import EngineEvent, EngineEventKind
from roboto.engines.stub import StubEngine
from roboto.issues.port import Issue, IssueId, IssueRef, PrId
from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.orchestrator.model import Engine, Error, GithubEvent, InteractionKind, Run, RunState
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok, Result
from roboto.web.console import build_console, normalize_repo

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_TOKEN = "console-secret"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


async def _seed(store: InMemoryStore, tenant: str = "acme", key: str = "k") -> int:
    event = GithubEvent(
        tenant=tenant, repo=f"{tenant}/app", issue_id="7", agent="impl", idempotency_key=key
    )
    run, _ = await store.insert_run_if_absent(event, _T0)
    return run.id


def _client(store: InMemoryStore) -> httpx.AsyncClient:
    app = build_console(store, tenant="acme", token=_TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_healthz_is_public() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.get("/healthz")
        assert resp.status_code == 200
        # front distingue de "setup"; engine "" = sem motor (aviso no cockpit, #277)
        body = resp.json()
        assert body.pop("autonomy") in ("careful", "normal", "free")  # modo (robusto ao env)
        assert isinstance(body.pop("wip_limit"), int)  # paralelismo (J), robusto ao env
        assert body == {"ok": True, "mode": "running", "engine": ""}


async def test_autonomy_set_valida_e_persiste() -> None:
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    async with _client(store) as c:
        ok = await c.put("/autonomy", json={"level": "careful"}, headers=hdr)
        assert ok.status_code == 200 and ok.json()["autonomy"] == "careful"
        # persistiu no app_config (fonte única) e o healthz reflete
        assert (await store.get_app_config())["ROBOTO_AUTONOMY"] == "careful"
        assert (await c.get("/healthz")).json()["autonomy"] == "careful"
        # nível inválido → 400; sem token → 401
        assert (await c.put("/autonomy", json={"level": "x"}, headers=hdr)).status_code == 400
        assert (await c.put("/autonomy", json={"level": "free"})).status_code == 401


async def test_wip_get_e_set_valida_e_persiste(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROBOTO_WIP_LIMIT", "3")
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    async with _client(store) as c:
        # GET lê o valor corrente (do env)
        assert (await c.get("/wip", headers=hdr)).json() == {"wip_limit": 3}
        # POST clampa/persiste no app_config (fonte única) + reflete no env e no healthz
        ok = await c.post("/wip", json={"wip_limit": 2}, headers=hdr)
        assert ok.status_code == 200 and ok.json() == {"wip_limit": 2}
        assert (await store.get_app_config())["ROBOTO_WIP_LIMIT"] == "2"
        assert (await c.get("/wip", headers=hdr)).json() == {"wip_limit": 2}
        assert (await c.get("/healthz")).json()["wip_limit"] == 2
        # 0 = sem limite (sequencial é 1); valores válidos passam
        assert (await c.post("/wip", json={"wip_limit": 0}, headers=hdr)).json() == {"wip_limit": 0}
        # negativo e não-inteiro → 400; sem token → 401
        assert (await c.post("/wip", json={"wip_limit": -1}, headers=hdr)).status_code == 400
        assert (await c.post("/wip", json={"wip_limit": "x"}, headers=hdr)).status_code == 400
        assert (await c.post("/wip", json={"wip_limit": 1})).status_code == 401


async def test_flags_toggles_e_persiste(monkeypatch: pytest.MonkeyPatch) -> None:
    # pré-seta via monkeypatch p/ AUTO-RESTAURAR no teardown (o handler muta os.environ direto →
    # sem isto ROBOTO_AUTO_MERGE=1 vazaria p/ os testes do pr_cycle).
    monkeypatch.setenv("ROBOTO_CLOSE_MINORS", "0")
    monkeypatch.setenv("ROBOTO_AUTO_MERGE", "0")
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    async with _client(store) as c:
        # close_minors liga → persiste + reflete no GET (que traz as DUAS flags)
        on = await c.put("/flags", json={"close_minors": True}, headers=hdr)
        assert on.status_code == 200 and on.json()["close_minors"] is True
        assert (await store.get_app_config())["ROBOTO_CLOSE_MINORS"] == "1"
        got = (await c.get("/flags", headers=hdr)).json()
        assert got["close_minors"] is True and "auto_merge" in got
        # auto_merge (o sério) liga independente
        am = await c.put("/flags", json={"auto_merge": True}, headers=hdr)
        assert am.json()["auto_merge"] is True
        assert (await store.get_app_config())["ROBOTO_AUTO_MERGE"] == "1"
        # desliga close_minors (auto_merge permanece)
        off = await c.put("/flags", json={"close_minors": False}, headers=hdr)
        assert off.json()["close_minors"] is False and off.json()["auto_merge"] is True
        # payload sem flag conhecida → 400; sem token → 401
        assert (await c.put("/flags", json={"x": 1}, headers=hdr)).status_code == 400
        assert (await c.put("/flags", json={"close_minors": True})).status_code == 401


async def test_engine_switch_persiste_e_sinaliza_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    # pré-seta via monkeypatch p/ AUTO-RESTAURAR no teardown (o handler muta os.environ direto).
    monkeypatch.setenv("ROBOTO_ENGINE", "claude_code")
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    app = build_console(store, tenant="acme", token=_TOKEN, engine="claude_code")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # em execução = motor do boot; sem troca → nada pendente; opções incluem os 3 + "sem motor"
        got = (await c.get("/engine", headers=hdr)).json()
        assert got["running"] == "claude_code" and got["saved"] == "claude_code"
        assert got["pending_restart"] is False
        assert {"claude_code", "codex", "aider", ""} == set(got["options"])
        # trocar p/ codex: PERSISTE e sinaliza restart; o motor EM EXECUÇÃO não muda (vale no boot)
        sw = await c.put("/engine", json={"engine": "codex"}, headers=hdr)
        assert sw.status_code == 200
        body = sw.json()
        assert body["running"] == "claude_code" and body["saved"] == "codex"
        assert body["pending_restart"] is True
        assert (await store.get_app_config())["ROBOTO_ENGINE"] == "codex"
        # motor inválido → 400; sem token → 401
        assert (await c.put("/engine", json={"engine": "xpto"}, headers=hdr)).status_code == 400
        assert (await c.put("/engine", json={"engine": "codex"})).status_code == 401


async def test_restart_endpoint_chama_self_exit_injetado() -> None:
    # Botão "Reiniciar para aplicar" (#455): POST /restart com bearer chama o reinício injetado
    # (stub, p/ nunca matar o processo no teste) e devolve {"restarting": true}; sem token → 401 e
    # o stub NÃO é chamado.
    store = InMemoryStore()
    calls: list[int] = []
    app = build_console(
        store, tenant="acme", token=_TOKEN, restart_daemon=lambda: calls.append(1)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # sem token → 401 e o reinício NÃO dispara
        assert (await c.post("/restart")).status_code == 401
        assert calls == []
        # com bearer → 200 {"restarting": true} e o stub foi chamado 1x
        ok = await c.post("/restart", headers=_AUTH)
        assert ok.status_code == 200 and ok.json() == {"restarting": True}
        assert calls == [1]


async def test_issue_provider_switch_persiste_e_sinaliza_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pré-seta via monkeypatch p/ AUTO-RESTAURAR no teardown (o handler muta os.environ direto).
    monkeypatch.setenv("ROBOTO_ISSUE_PROVIDER", "github")
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    # jira CONFIGURADO (credencial presente) → selecionável; monday/trello NÃO → recusados c/ dica.
    app = build_console(
        store, tenant="acme", token=_TOKEN, issue_provider="github",
        issue_providers_configured=("github", "native", "jira"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # em execução = origem do boot; sem troca → nada pendente; opções trazem o roadmap completo
        got = (await c.get("/issue-provider", headers=hdr)).json()
        assert got["running"] == "github" and got["saved"] == "github"
        assert got["pending_restart"] is False
        assert got["options"] == ["github", "native", "jira", "monday", "trello"]
        # `configured` traz só as selecionáveis AGORA (jira entrou por ter credencial)
        assert got["configured"] == ["github", "native", "jira"]
        # trocar p/ native: PERSISTE e sinaliza restart; origem EM EXECUÇÃO não muda (vale no boot)
        sw = await c.put("/issue-provider", json={"value": "native"}, headers=hdr)
        assert sw.status_code == 200
        body = sw.json()
        assert body["running"] == "github" and body["saved"] == "native"
        assert body["pending_restart"] is True
        assert (await store.get_app_config())["ROBOTO_ISSUE_PROVIDER"] == "native"
        # github também é aceito e persiste
        back = await c.put("/issue-provider", json={"value": "github"}, headers=hdr)
        assert back.status_code == 200 and back.json()["saved"] == "github"
        # jira CONFIGURADO → 200 (persiste)
        ok_jira = await c.put("/issue-provider", json={"value": "jira"}, headers=hdr)
        assert ok_jira.status_code == 200 and ok_jira.json()["saved"] == "jira"
        # monday NÃO configurado → 400 com dica de credencial (nomeia a env var)
        rej = await c.put("/issue-provider", json={"value": "monday"}, headers=hdr)
        assert rej.status_code == 400
        assert "monday" in rej.json()["error"] and "MONDAY_API_TOKEN" in rej.json()["error"]
        # origem totalmente desconhecida → 400 genérico; sem token → 401
        assert (
            await c.put("/issue-provider", json={"value": "xpto"}, headers=hdr)
        ).status_code == 400
        assert (await c.put("/issue-provider", json={"value": "native"})).status_code == 401
        assert (await c.get("/issue-provider")).status_code == 401


async def test_forge_switch_persiste_e_sinaliza_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # espelha EXATAMENTE o teste de /issue-provider, mas para o eixo do code forge (trilha Q, #456).
    monkeypatch.setenv("ROBOTO_FORGE", "github")
    monkeypatch.delenv("GITHUB_API_TOKEN", raising=False)
    monkeypatch.delenv("ROBOTO_GIT_TRANSPORT", raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    # gitlab CONFIGURADO (credencial presente) → selecionável; o default github segue byte-idêntico.
    app = build_console(
        store, tenant="acme", token=_TOKEN, forge="github",
        forges_configured=("github", "gitlab"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        got = (await c.get("/forge", headers=hdr)).json()
        assert got["running"] == "github" and got["saved"] == "github"
        assert got["pending_restart"] is False
        assert got["options"] == ["github", "gitlab"]
        assert got["configured"] == ["github", "gitlab"]
        # a credencial git MORA neste card (#455): sem token/chave ⇒ flags false; transporte https.
        assert got["token_set"] is False and got["transport"] == "https"
        assert got["ssh_key_set"] is False and got["ssh_public_key"] == ""
        # trocar p/ gitlab: PERSISTE e sinaliza restart; forge EM EXECUÇÃO não muda (vale no boot).
        sw = await c.put("/forge", json={"value": "gitlab"}, headers=hdr)
        assert sw.status_code == 200
        body = sw.json()
        assert body["running"] == "github" and body["saved"] == "gitlab"
        assert body["pending_restart"] is True
        assert (await store.get_app_config())["ROBOTO_FORGE"] == "gitlab"
        # github também é aceito e persiste.
        back = await c.put("/forge", json={"value": "github"}, headers=hdr)
        assert back.status_code == 200 and back.json()["saved"] == "github"
        # sem token → 401 em GET e PUT.
        assert (await c.put("/forge", json={"value": "gitlab"})).status_code == 401
        assert (await c.get("/forge")).status_code == 401


async def test_forge_rejects_unconfigured_gitlab_with_cred_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ROBOTO_FORGE", "github")
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    # só github configurado (default, byte-idêntico) → gitlab NÃO selecionável.
    app = build_console(store, tenant="acme", token=_TOKEN, forge="github")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        got = (await c.get("/forge", headers=hdr)).json()
        assert got["configured"] == ["github"]
        # gitlab sem credencial → 400 com a dica das env vars (nomeia GITLAB_TOKEN/HOST).
        rej = await c.put("/forge", json={"value": "gitlab"}, headers=hdr)
        assert rej.status_code == 400
        assert "gitlab" in rej.json()["error"] and "GITLAB_TOKEN" in rej.json()["error"]
        # forge totalmente desconhecido → 400 genérico.
        assert (await c.put("/forge", json={"value": "xpto"}, headers=hdr)).status_code == 400


def test_normalize_repo_forms() -> None:
    # as 4 formas aceitas → canônico owner/repo + grupo aninhado do GitLab.
    assert normalize_repo("https://github.com/owner/repo") == "owner/repo"
    assert normalize_repo("https://github.com/owner/repo.git") == "owner/repo"
    assert normalize_repo("https://gitlab.example.com/owner/repo/") == "owner/repo"
    assert normalize_repo("git@github.com:owner/repo.git") == "owner/repo"
    assert normalize_repo("  owner/repo  ") == "owner/repo"
    assert normalize_repo("owner/repo.git") == "owner/repo"
    # grupo aninhado do GitLab (2+ segmentos) É válido → caminho completo.
    assert normalize_repo("https://gitlab.com/group/sub/project") == "group/sub/project"
    assert normalize_repo("group/sub/project") == "group/sub/project"
    # inválidos: vazio, sem "/", só 1 segmento → ValueError nomeando a origin.
    for bad in ("", "   ", "semdbarra", "https://github.com/soowner"):
        with pytest.raises(ValueError, match="origin inválido"):
            normalize_repo(bad)


async def test_repos_get_e_put_normaliza_persiste_e_sinaliza_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pré-seta via monkeypatch p/ AUTO-RESTAURAR no teardown (o handler muta os.environ direto).
    monkeypatch.setenv("ROBOTO_REPOS", "acme/app")
    monkeypatch.setenv("ROBOTO_DEFAULT_REPO", "acme/app")
    monkeypatch.delenv("GITHUB_API_TOKEN", raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    app = build_console(
        store, tenant="acme", token=_TOKEN,
        repos=["acme/app"], default_repo="acme/app", github_token_set=False,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # GET: os repos/default bootados; sem troca ⇒ nada pendente. A credencial git MUDOU pro card
        # "Code forge" (/forge) — /repos não traz mais token/transporte/ssh.
        got = (await c.get("/repos", headers=hdr)).json()
        assert got["repos"] == ["acme/app"] and got["default"] == "acme/app"
        assert got["options_source"] == "manual"
        assert got["pending_restart"] is False
        assert "token_set" not in got and "transport" not in got
        assert "ssh_key_set" not in got and "ssh_public_key" not in got
        # PUT: a URL normaliza p/ acme/app; persiste ROBOTO_REPOS/ROBOTO_DEFAULT_REPO e ecoa.
        put = await c.put(
            "/repos",
            json={
                "repos": ["https://github.com/acme/app", "acme/api"],
                "default": "acme/app",
            },
            headers=hdr,
        )
        assert put.status_code == 200
        body = put.json()
        assert body["repos"] == ["acme/app", "acme/api"] and body["default"] == "acme/app"
        assert body["pending_restart"] is True  # conjunto salvo difere do bootado
        cfg = await store.get_app_config()
        assert cfg["ROBOTO_REPOS"] == "acme/app,acme/api"
        assert cfg["ROBOTO_DEFAULT_REPO"] == "acme/app"
        # origin inválida → 400 nomeando a origin; default fora do conjunto → 400.
        bad = await c.put(
            "/repos", json={"repos": ["semdbarra"], "default": "semdbarra"}, headers=hdr
        )
        assert bad.status_code == 400 and "origin inválido" in bad.json()["error"]
        out = await c.put(
            "/repos", json={"repos": ["acme/app"], "default": "acme/other"}, headers=hdr
        )
        assert out.status_code == 400 and "acme/other" in out.json()["error"]
        # sem token → 401 em GET e PUT.
        assert (await c.get("/repos")).status_code == 401
        assert (await c.put("/repos", json={"repos": ["a/b"], "default": "a/b"})).status_code == 401


async def test_forge_put_token_persiste_e_marca_definido(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a credencial git MIGROU pro card "Code forge" (#455): o token vai pelo PUT /forge.
    monkeypatch.setenv("ROBOTO_FORGE", "github")
    monkeypatch.delenv("GITHUB_API_TOKEN", raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    app = build_console(store, tenant="acme", token=_TOKEN, forge="github")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        assert (await c.get("/forge", headers=hdr)).json()["token_set"] is False
        put = await c.put(
            "/forge",
            json={"value": "github", "token": "ghp_x"},
            headers=hdr,
        )
        assert put.status_code == 200
        body = put.json()
        # token NUNCA é ecoado; só o sinal token_set vira true.
        assert body["token_set"] is True
        assert "ghp_x" not in put.text and "token" not in body
        # GITHUB_API_TOKEN persistiu no app_config.
        assert (await store.get_app_config())["GITHUB_API_TOKEN"] == "ghp_x"


async def test_forge_ssh_keygen_gera_persiste_e_nao_ecoa_privada(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # keygen MIGROU pro card "Code forge" (#455): POST /forge/ssh-keygen (não mais /repos/...).
    monkeypatch.setenv("ROBOTO_FORGE", "github")
    monkeypatch.delenv("ROBOTO_SSH_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("ROBOTO_SSH_PUBLIC_KEY", raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    app = build_console(store, tenant="acme", token=_TOKEN, forge="github")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        resp = await c.post("/forge/ssh-keygen", headers=hdr)
        assert resp.status_code == 200
        body = resp.json()
        # devolve a PÚBLICA (ssh-ed25519 …) e SÓ ela — nada de privada no JSON.
        assert body["public_key"].startswith("ssh-ed25519 ")
        assert list(body.keys()) == ["public_key"]
        assert "PRIVATE KEY" not in resp.text
        # privada persistida (selada em repouso pela store) + pública tb no app_config.
        cfg = await store.get_app_config()
        assert "PRIVATE KEY" in cfg["ROBOTO_SSH_PRIVATE_KEY"]
        assert cfg["ROBOTO_SSH_PUBLIC_KEY"] == body["public_key"]
        # GET /forge reflete: ssh_key_set=true + a pública exposta; token nunca.
        got = (await c.get("/forge", headers=hdr)).json()
        assert got["ssh_key_set"] is True
        assert got["ssh_public_key"] == body["public_key"]
        # a rota antiga sumiu (405/404), e sem token → 401.
        assert (await c.post("/repos/ssh-keygen", headers=hdr)).status_code in (404, 405)
        assert (await c.post("/forge/ssh-keygen")).status_code == 401


async def test_forge_put_transport_ssh_persiste_e_valida(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # transporte git MIGROU pro card "Code forge" (#455): vai pelo PUT /forge.
    monkeypatch.setenv("ROBOTO_FORGE", "github")
    monkeypatch.delenv("ROBOTO_GIT_TRANSPORT", raising=False)
    monkeypatch.delenv("ROBOTO_SSH_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("ROBOTO_SSH_PUBLIC_KEY", raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    app = build_console(store, tenant="acme", token=_TOKEN, forge="github", git_transport="https")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # GET inicial: transporte https (default), sem chave, nada pendente.
        got = (await c.get("/forge", headers=hdr)).json()
        assert got["transport"] == "https"
        assert got["ssh_key_set"] is False and got["ssh_public_key"] == ""
        assert got["pending_restart"] is False
        # PUT transport=ssh: persiste ROBOTO_GIT_TRANSPORT + marca pending (difere do boot https).
        put = await c.put(
            "/forge",
            json={"value": "github", "transport": "ssh"},
            headers=hdr,
        )
        assert put.status_code == 200
        body = put.json()
        assert body["transport"] == "ssh" and body["pending_restart"] is True
        assert (await store.get_app_config())["ROBOTO_GIT_TRANSPORT"] == "ssh"
        # transporte inválido → 400.
        bad = await c.put(
            "/forge",
            json={"value": "github", "transport": "bogus"},
            headers=hdr,
        )
        assert bad.status_code == 400 and "transporte inválido" in bad.json()["error"]


async def test_issue_status_map_edita_persiste_e_sinaliza_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from roboto.config import IssueProvidersConfig

    # AUTO-RESTAURA no teardown (os handlers mutam os.environ direto).
    for k in (
        "JIRA_STATUS_MAP", "MONDAY_STATUS_MAP",
        "MONDAY_STATUS_COLUMN", "MONDAY_LABELS_COLUMN",
        "MONDAY_PEOPLE_COLUMN", "MONDAY_BODY_COLUMN",
    ):
        monkeypatch.delenv(k, raising=False)
    store = InMemoryStore()
    hdr = {"authorization": f"Bearer {_TOKEN}"}
    # jira + monday CONFIGURADOS (github/native/trello não entram no de→para editável);
    # bootou com um status_map do jira → trocar o SALVO sinaliza restart.
    backends = IssueProvidersConfig(jira_status_map={"Backlog": "backlog"})
    app = build_console(
        store, tenant="acme", token=_TOKEN,
        issue_providers_configured=("github", "native", "jira", "monday"),
        issue_backends=backends,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        got = (await c.get("/issue-status-map", headers=hdr)).json()
        provs = got["providers"]
        # só jira + monday (github/native sem de→para; trello não configurado)
        assert set(provs) == {"jira", "monday"}
        # jira: map SALVO vazio (nada no env) ≠ bootado ({Backlog:backlog}) → pending_restart
        assert provs["jira"]["map"] == {}
        assert provs["jira"]["default"]["To Do"] == "to-do"  # default do adapter (slug canônico)
        assert provs["jira"]["pending_restart"] is True
        # monday traz as 4 colunas; sem de→para ainda; bootou vazio → nada pendente
        assert set(provs["monday"]["columns"]) == {"status", "labels", "people", "body"}
        assert provs["monday"]["pending_restart"] is False
        assert "columns" not in provs["jira"]
        # PUT jira com um mapa VÁLIDO → persiste (os.environ + app_config) e ecoa o estado
        ok = await c.put(
            "/issue-status-map",
            json={"provider": "jira", "map": {"Backlog": "backlog", "Em teste": "in-review"}},
            headers=hdr,
        )
        assert ok.status_code == 200
        import json as _json

        saved = _json.loads((await store.get_app_config())["JIRA_STATUS_MAP"])
        assert saved == {"Backlog": "backlog", "Em teste": "in-review"}
        echoed = ok.json()["providers"]["jira"]["map"]
        assert echoed == {"Backlog": "backlog", "Em teste": "in-review"}
        # PUT monday com colunas → persiste as 4 chaves
        okm = await c.put(
            "/issue-status-map",
            json={
                "provider": "monday",
                "map": {"Working on it": "in-progress"},
                "columns": {"status": "status5", "labels": "tags", "people": "pessoa",
                            "body": "texto"},
            },
            headers=hdr,
        )
        assert okm.status_code == 200
        cfg = await store.get_app_config()
        assert cfg["MONDAY_STATUS_COLUMN"] == "status5" and cfg["MONDAY_BODY_COLUMN"] == "texto"
        assert okm.json()["providers"]["monday"]["columns"]["labels"] == "tags"
        # slug inválido → 400 nomeando o slug ruim
        bad = await c.put(
            "/issue-status-map",
            json={"provider": "jira", "map": {"X": "nope"}}, headers=hdr,
        )
        assert bad.status_code == 400 and "nope" in bad.json()["error"]
        # native vazio → 400
        empty = await c.put(
            "/issue-status-map",
            json={"provider": "jira", "map": {"  ": "backlog"}}, headers=hdr,
        )
        assert empty.status_code == 400
        # provedor não configurado (trello) → 400
        nope = await c.put(
            "/issue-status-map",
            json={"provider": "trello", "map": {}}, headers=hdr,
        )
        assert nope.status_code == 400
        # provedor desconhecido → 400
        assert (
            await c.put("/issue-status-map", json={"provider": "xpto", "map": {}}, headers=hdr)
        ).status_code == 400
        # 401 guards
        assert (await c.get("/issue-status-map")).status_code == 401
        assert (
            await c.put("/issue-status-map", json={"provider": "jira", "map": {}})
        ).status_code == 401


async def test_healthz_reports_engine() -> None:
    store = InMemoryStore()
    app = build_console(store, tenant="acme", token=_TOKEN, engine="claude_code")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        resp = await c.get("/healthz")
        assert resp.json()["engine"] == "claude_code"


async def test_viewer_is_served() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.get("/")
        assert resp.status_code == 200
        assert "Potter" in resp.text  # a página (dados exigem o token via JS)
        fav = await c.get("/favicon.svg")
        assert fav.status_code == 200
        assert fav.headers["content-type"].startswith("image/svg")
        assert "path" in fav.text  # o raio


async def test_pwa_manifest_and_service_worker_are_public() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        man = await c.get("/manifest.webmanifest")  # público: não exige token
        assert man.status_code == 200
        assert man.headers["content-type"].startswith("application/manifest+json")
        assert '"display":"standalone"' in man.text and "/favicon.svg" in man.text
        sw = await c.get("/sw.js")
        assert sw.status_code == 200
        assert "javascript" in sw.headers["content-type"]
        assert "addEventListener('fetch'" in sw.text  # handler = pré-requisito de instalável
        # AUTO-UPDATE: versão do shell injetada (não o `v1` fixo) + no-cache p/ o browser revalidar.
        assert "__SHELL_VERSION__" not in sw.text  # o placeholder foi substituído
        assert "potter-shell-" in sw.text and "potter-shell-v1" not in sw.text
        assert "no-cache" in sw.headers.get("cache-control", "")


def test_sw_version_muda_com_o_conteudo_do_build(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from pathlib import Path

    from roboto.web import console as _con

    idx = tmp_path / "index.html"
    idx.write_text("<html>build-A</html>")
    monkeypatch.setattr(_con, "_SPA_INDEX", Path(idx))
    v1 = _con._sw_version()
    idx.write_text("<html>build-B (assets re-hasheados)</html>")
    v2 = _con._sw_version()
    assert v1 != v2 and len(v1) == 12  # hash curto, muda quando o build muda


async def test_served_page_references_pwa_manifest() -> None:
    # Vale para o SPA buildado OU o fallback legado: ambos referenciam o manifest e a marca.
    store = InMemoryStore()
    async with _client(store) as c:
        page = (await c.get("/")).text
        assert "Potter" in page and "manifest.webmanifest" in page


def test_extract_proposal_prefers_markers() -> None:
    # O corpo limpo é o que está ENTRE os marcadores — sem o preâmbulo nem comentário de fora.
    from roboto.app.loops import ISSUE_BODY_END, ISSUE_BODY_START
    from roboto.web.console import _extract_proposal

    draft = f"{ISSUE_BODY_START}\n## Contexto\nX\n{ISSUE_BODY_END}"
    msgs = ["Vou ler o repo primeiro…", f"Pronto, segue a proposta:\n{draft}\nQualquer dúvida?"]
    assert _extract_proposal(msgs) == "## Contexto\nX"
    # robustez: o modelo quebra os `===` numa linha à parte (markdown trata como régua)
    broken = "===\nISSUE-INICIO===\n## Contexto\nX\n===\nISSUE-FIM===\nqualquer dúvida?"
    assert _extract_proposal([broken]) == "## Contexto\nX"


def test_extract_proposal_fallback_without_markers() -> None:
    # Runs antigos / refino via chat (sem marcadores): cai na mensagem que parece issue refinada.
    from roboto.web.console import _extract_proposal

    msgs = ["oi", "## Contexto\nblah\nCritérios de aceite\n- [ ] a"]
    assert "Critérios de aceite" in _extract_proposal(msgs)
    assert _extract_proposal([]) == ""
    # mensagem de erro de modelo NÃO vira proposta (refino falho → vazio, não o texto do erro)
    err = "There's an issue with the selected model (claude-opus-5-5). It may not exist..."
    assert _extract_proposal([err]) == ""


def test_extract_proposal_ignora_status_placeholder() -> None:
    # #455: refino que falhou (ex.: 401) deixa só mensagens de STATUS/placeholder — NÃO pode virar
    # "Aplicar na issue" (o catch-all max-by-len devolvia o placeholder mais longo como proposta).
    from roboto.web.console import _extract_proposal

    msgs = [
        "motor iniciado (fase=refine); aguardando atividade…",
        "Proposta emitida (sem marcadores para validar o DoR).",
    ]
    assert _extract_proposal(msgs) == ""


def test_legacy_viewer_has_pwa_and_cockpit_hooks() -> None:
    # Fallback embutido (sem build Node): segue PWA + terminal embutido + auto-refresh (Fatia 1).
    from roboto.web.viewer import VIEWER_HTML

    assert "register('/sw.js')" in VIEWER_HTML and "toggleAuto" in VIEWER_HTML
    assert "class=term" in VIEWER_HTML and 'rel="manifest"' in VIEWER_HTML


async def test_serves_legacy_viewer_when_spa_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    # Sem build do SPA (dev/checkout sem Node), o console cai no viewer legado embutido.
    import roboto.web.console as console_mod

    monkeypatch.setattr(console_mod, "_SPA_INDEX", Path("/nao/existe/index.html"))
    store = InMemoryStore()
    async with _client(store) as c:
        page = (await c.get("/")).text
        assert "toggleAuto" in page  # marca do viewer legado


async def test_costs_endpoint() -> None:
    store = InMemoryStore()
    await store.record_llm_call(
        tenant="acme", run_id=1, provider="openrouter", model="qwen/qwen3-coder",
        tier="frontier", tokens_in=1000, tokens_out=200, cost_usd=0.48, now=_T0,
    )
    async with _client(store) as c:
        assert (await c.get("/costs")).status_code == 401  # exige token
        data = (await c.get("/costs", headers=_AUTH)).json()
        assert data["totals"]["tokens"] == 1200
        assert len(data["calls"]) == 1


async def test_costs_by_execution_aggregation() -> None:
    store = InMemoryStore()
    for rid, tin in ((1, 100), (1, 50), (2, 10)):
        await store.record_llm_call(
            tenant="acme", run_id=rid, provider="openrouter", model="m", tier="t",
            tokens_in=tin, tokens_out=0, cost_usd=tin / 1000, now=_T0,
        )
    async with _client(store) as c:
        data = (await c.get("/costs", headers=_AUTH)).json()
        by = {e["run_id"]: e for e in data["by_execution"]}
        assert by[1]["tokens"] == 150 and by[2]["tokens"] == 10  # soma por execução


async def test_execution_detail_includes_cost() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    await store.record_llm_call(
        tenant="acme", run_id=run_id, provider="o", model="m", tier="t",
        tokens_in=300, tokens_out=200, cost_usd=0.5, now=_T0,
    )
    async with _client(store) as c:
        detail = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        assert detail["cost"] == {"tokens": 500, "cost_usd": 0.5}


async def test_issue_events_phases_sao_objeto_com_custo() -> None:
    # CONTRATO (289479d): o front espera phases = run_id → {agent, state, tokens, cost_usd}, NÃO a
    # string crua do agente. Mandar string deixava o card SEM label/estado/custo (ph.agent de "impl"
    # = undefined). Fixa o shape p/ não regredir.
    store = InMemoryStore()
    run_id = await _seed(store)  # run impl da issue "7"
    await store.record_llm_call(
        tenant="acme", run_id=run_id, provider="o", model="m", tier="t",
        tokens_in=300, tokens_out=200, cost_usd=0.5, now=_T0,
    )
    async with _client(store) as c:
        data = (await c.get("/issues/7/events", headers=_AUTH)).json()
        ph = data["phases"][str(run_id)]
        assert isinstance(ph, dict)  # OBJETO, não string
        assert ph["agent"] == "impl" and ph["state"] == "queued"
        assert ph["tokens"] == 500 and ph["cost_usd"] == 0.5  # custo por fase preenchido


async def test_overview_counts_runs_by_state() -> None:
    from roboto.orchestrator.model import RunState

    store = InMemoryStore()
    r1 = await _seed(store, key="a")
    r2 = await _seed(store, key="b")
    await store.set_state(r1, RunState.RUNNING, _T0)
    await store.set_state(r2, RunState.FAILED, _T0)
    async with _client(store) as c:
        assert (await c.get("/overview")).status_code == 401  # exige token
        ov = (await c.get("/overview", headers=_AUTH)).json()
    assert ov["total"] == 2
    assert ov["active"] == 1  # 1 running
    assert ov["wip_limit"] == 0  # sem limite por default
    assert ov["failed"] == 1
    assert ov["by_state"]["running"] == 1 and ov["by_state"]["failed"] == 1
    assert ov["by_state"]["done"] == 0  # zero-fill p/ UI estável


async def test_costs_includes_budget_status() -> None:
    from datetime import UTC, datetime

    from roboto.web.console import build_console

    store = InMemoryStore()
    await _seed(store)
    # gasto NO MÊS corrente (o endpoint agrega desde o 1º dia do mês via now())
    await store.record_llm_call(
        tenant="acme", run_id=None, provider="o", model="m", tier="t",
        tokens_in=0, tokens_out=0, cost_usd=8.0, now=datetime.now(UTC),
    )
    app = build_console(store, tenant="acme", token=_TOKEN, budget_usd=10.0)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        data = (await c.get("/costs", headers=_AUTH)).json()
    assert data["budget"]["cap_usd"] == 10.0
    assert data["budget"]["spent_usd"] == 8.0
    assert data["budget"]["pct"] == 0.8 and data["budget"]["alert"] is True


async def test_execution_detail_includes_tool_usage() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    for tool, n in {"mcp__code-intel__find_references": 3, "Read": 1, "Bash": 2}.items():
        for _ in range(n):
            await store.append_session_event(
                "acme", run_id, "tool_call", _T0, tool=tool
            )
    async with _client(store) as c:
        detail = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        tu = detail["tool_usage"]
        assert tu["total"] == 6
        assert tu["by_category"]["semantic"] == 3
        assert tu["by_category"]["read_full"] == 1
        assert tu["by_category"]["shell"] == 2
        assert tu["efficiency"] == 0.75  # 3 semânticas / (3 + 1 Read)


async def test_revert_endpoint_enqueues_and_links_pr() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    async with _client(store) as c:
        # sem PR -> 409 (nada a reverter)
        assert (await c.post(f"/executions/{run_id}/revert", headers=_AUTH)).status_code == 409
    await store.set_execution_pr(run_id, 42, "https://gh/x/pull/42", "diff", _T0)
    async with _client(store) as c:
        assert (await c.post(f"/executions/{run_id}/revert")).status_code == 401  # exige token
        r = (await c.post(f"/executions/{run_id}/revert", headers=_AUTH)).json()
    assert r["reverting_pr"] == 42
    revert_run = store._runs[r["run_id"]]  # type: ignore[attr-defined]
    assert revert_run.agent == "revert"
    linked = await store.get_execution_pr(r["run_id"])  # PR a reverter ligado ao run de revert
    assert linked is not None and linked.number == 42


async def test_execution_detail_includes_risk_from_cached_diff() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    async with _client(store) as c:
        # sem PR -> risco baixo (nada a avaliar)
        d0 = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        assert d0["risk"]["level"] == "baixo"
    # diff cacheado tocando CI/CD -> risco alto, sem recomputar git
    diff = "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n+run: deploy"
    await store.set_execution_pr(run_id, 42, "https://gh/x/pull/42", diff, _T0)
    async with _client(store) as c:
        d1 = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        assert d1["risk"]["level"] == "alto"
        assert any("CI/CD" in r for r in d1["risk"]["reasons"])


async def test_pr_diff_endpoint() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    async with _client(store) as c:
        assert (await c.get(f"/executions/{run_id}/diff")).status_code == 401  # sem token
        empty = (await c.get(f"/executions/{run_id}/diff", headers=_AUTH)).json()
        assert empty["number"] is None and empty["diff"] == ""  # sem PR ainda
    await store.set_execution_pr(run_id, 42, "https://gh/x/pull/42", "diff --git\n+ok", _T0)
    async with _client(store) as c:
        d = (await c.get(f"/executions/{run_id}/diff", headers=_AUTH)).json()
        assert d["number"] == 42 and "+ok" in d["diff"]


class _FakeIssues:
    """Fake canônico do ``Forge`` (issue + PR) que o console consome — espelha o ``_FakeGithub`` do
    test_pr_cycle. Issue keyed por ``IssueId``, PR por ``PrId``; os hooks de asserção (``updated``/
    ``commented``/``reviewed``) guardam o NÚMERO p/ os testes seguirem valendo."""

    def __init__(
        self, items: list[tuple[int, str, list[str]]], body: str = "corpo da issue",
        ci_failures: str = "", mergeable_state: str = "clean",
    ) -> None:
        self._items = items
        self._body = body
        self._ci_failures = ci_failures
        self._mergeable_state = mergeable_state

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        return Ok(self._ci_failures)  # "" = CI verde (default)

    async def pr_mergeable_state(self, id: PrId) -> Result[str, Error]:
        return Ok(self._mergeable_state)  # default sem conflito

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        return Ok(
            [
                Issue(
                    id=IssueId.github(workspace, n), title=t, body=self._body, labels=list(lbls),
                )
                for n, t, lbls in self._items
            ]
        )

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        return Ok(Issue(id=id, title=f"issue #{id.number}", body=self._body))

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        return Ok([])

    async def update_issue(
        self, id: IssueId, *, title: str, body: str
    ) -> Result[None, Error]:
        self.updated: tuple[int, str, str] = (id.number, title, body)
        return Ok(None)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        self.commented = (id.number, body)
        return Ok(None)

    async def list_open_prs_titled(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        return Ok([])

    async def get_pr(self, id: PrId) -> Result[tuple[str, str], Error]:
        return Ok((f"PR #{id.number}", "autor-humano"))

    async def get_pr_diff(self, id: PrId) -> Result[str, Error]:
        return Ok("diff --git a/x.ts b/x.ts\n+ok")

    async def get_pr_comments(self, id: PrId) -> Result[list[str], Error]:
        return Ok([])

    async def comment_pr(self, id: PrId, body: str) -> Result[None, Error]:
        self.commented_pr = (id.number, body)
        return Ok(None)

    async def submit_review(
        self, id: PrId, body: str, comments: list[tuple[str, int, str]]
    ) -> Result[None, Error]:
        self.reviewed = (id.number, body)
        return Ok(None)


class _FakeGateway:
    """Gateway de modelo fake: devolve um texto canônico (sem rede) p/ testar o refino."""

    def __init__(self, text: str) -> None:
        self._text = text

    async def complete(
        self, messages: list[ChatMessage], tier: Tier
    ) -> Result[Completion, Error]:
        return Ok(Completion(text=self._text, model="fake"))


async def test_issues_endpoint_lists_open() -> None:
    store = InMemoryStore()
    src = _FakeIssues(
        [(180, "rate limit distribuído", ["feat", "roboto"]), (112, "targeting", ["feat"])]
    )
    app = build_console(store, tenant="acme", token=_TOKEN, issues=src, default_repo="acme/app")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        assert (await c.get("/issues")).status_code == 401  # exige token
        data = (await c.get("/issues", headers=_AUTH)).json()
        assert data["repo"] == "acme/app"
        assert [i["number"] for i in data["issues"]] == [180, 112]
        assert data["issues"][0]["title"] == "rate limit distribuído"
        assert data["issues"][0]["labels"] == ["feat", "roboto"]


async def test_review_action_creates_visible_execution() -> None:
    # visibilidade (M/O): revisar um PR vira uma EXECUÇÃO (aparece em Execuções/Monitor), não só
    # um retorno efêmero — sobrevive a refresh.
    store = InMemoryStore()
    src = _FakeIssues([])  # gateway "" → sem findings → aprovado
    async with _console(
        store, issues=src, default_repo="acme/app", gateway=_FakeGateway("")
    ) as c:
        r = (await c.post("/prs/221/review", headers=_AUTH)).json()
    assert "run_id" in r
    runs = await store.list_runs("acme", 10)
    rev = [x for x in runs if x.agent == "review"]
    assert len(rev) == 1 and rev[0].issue_id == "221"
    assert str(rev[0].state) == "done"  # concluído e visível
    events = await store.session_events(rev[0].id, 0, 50)
    assert any("Veredito" in e.text for e in events)  # feed tem o veredito
    pr = await store.get_execution_pr(rev[0].id)
    assert pr is not None and pr.number == 221  # PR linkado (exec detail mostra diff/risco)


async def test_review_action_ci_vermelho_bloqueia() -> None:
    # gate de CI: o juiz lê o diff e aprovaria (gateway ""), mas os checks estão VERMELHOS → o
    # review NÃO pode aprovar; injeta um bloqueador com o erro real da CI (#333).
    store = InMemoryStore()
    src = _FakeIssues([], ci_failures="✖ verify: tsc error TS2322 em x.ts:42")
    async with _console(
        store, issues=src, default_repo="acme/app", gateway=_FakeGateway("")
    ) as c:
        r = (await c.post("/prs/333/review", headers=_AUTH)).json()
    assert r["approved"] is False
    assert any("CI vermelho" in i for i in r["issues"])


async def test_review_action_conflito_bloqueia() -> None:
    # GATE DE CONFLITO (caso do #368/#582): o juiz aprovaria (gateway ""), mas o PR CONFLITA com a
    # base (mergeable_state=dirty) → o review NÃO aprova; injeta o bloqueador de conflito.
    store = InMemoryStore()
    src = _FakeIssues([], mergeable_state="dirty")
    async with _console(
        store, issues=src, default_repo="acme/app", gateway=_FakeGateway("")
    ) as c:
        r = (await c.post("/prs/582/review", headers=_AUTH)).json()
    assert r["approved"] is False
    assert any("onflito" in i for i in r["issues"])


async def test_issues_endpoint_unconfigured() -> None:
    store = InMemoryStore()
    async with _client(store) as c:  # sem issue source nem repo
        data = (await c.get("/issues", headers=_AUTH)).json()
        assert data["issues"] == [] and "note" in data


def _console(store: InMemoryStore, **kw: object) -> httpx.AsyncClient:
    app = build_console(store, tenant="acme", token=_TOKEN, **kw)  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_issue_detail_with_dor() -> None:
    store = InMemoryStore()
    src = _FakeIssues([], body="corpo sem seções nem critérios")
    async with _console(store, issues=src, default_repo="acme/app") as c:
        d = (await c.get("/issues/180", headers=_AUTH)).json()
        assert d["number"] == 180 and d["title"] == "issue #180"
        assert d["dor"]["ready"] is False and d["dor"]["missing"]  # DoR incompleto


# corpo que passa o DoR estrutural: as 4 seções + 1 critério verificável sob 'Critérios de aceite'.
_DOR_OK = (
    "## Contexto\nblá\n## Escopo\nblá\n"
    "## Critérios de aceite\n- [ ] faz X\n## DoD\nblá"
)


async def test_readiness_issue_pronta() -> None:
    # balcão guiado de DoR (#455): issue completa → ready:true, missing:[] (determinístico).
    store = InMemoryStore()
    src = _FakeIssues([], body=_DOR_OK)
    async with _console(store, issues=src, default_repo="acme/app") as c:
        r = await c.get("/issues/180/readiness", headers=_AUTH)
        assert r.status_code == 200
        d = r.json()
        assert d["ready"] is True and d["missing"] == []
        assert d["blockers"] == []
        assert d["has_pending_proposal"] is False and d["pending_execution_id"] is None


async def test_readiness_issue_incompleta() -> None:
    # issue vazia → ready:false com as seções que faltam (Contexto/Escopo/Critérios/DoD).
    store = InMemoryStore()
    src = _FakeIssues([], body="corpo sem seções nem critérios")
    async with _console(store, issues=src, default_repo="acme/app") as c:
        d = (await c.get("/issues/180/readiness", headers=_AUTH)).json()
        assert d["ready"] is False
        assert any("Contexto" in m for m in d["missing"])
        assert any("DoD" in m for m in d["missing"])


async def test_readiness_requires_token() -> None:
    store = InMemoryStore()
    src = _FakeIssues([], body=_DOR_OK)
    async with _console(store, issues=src, default_repo="acme/app") as c:
        assert (await c.get("/issues/180/readiness")).status_code == 401


async def test_issue_refine_returns_question() -> None:
    store = InMemoryStore()
    async with _console(store, gateway=_FakeGateway("PERGUNTA: qual o DoD?")) as c:
        r = await c.post(
            "/issues/1/refine", headers=_AUTH, json={"transcript": [["user", "quero um placar"]]}
        )
        body = r.json()
        assert body["question"] == "qual o DoD?" and body["draft"] is None


async def test_issue_refine_without_model_is_409() -> None:
    store = InMemoryStore()
    async with _console(store) as c:  # sem gateway
        r = await c.post("/issues/1/refine", headers=_AUTH, json={"transcript": []})
        assert r.status_code == 409


async def test_proposal_and_apply() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    await store.append_session_event("acme", run_id, "message", _T0, text="deixa eu ler o repo…")
    await store.append_session_event("acme", run_id, "tool_call", _T0, tool="Read")
    proposta = "# Issue refinada\n## Contexto\n...\n## Critérios de aceite\n- [ ] x"
    await store.append_session_event("acme", run_id, "message", _T0, text=proposta)
    await store.append_session_event("acme", run_id, "message", _T0, text="erro do modelo")
    src = _FakeIssues([])
    async with _console(store, issues=src, default_repo="acme/app") as c:
        # proposal = a mensagem que PARECE issue refinada (não o "erro do modelo" que veio depois)
        prop = (await c.get(f"/executions/{run_id}/proposal", headers=_AUTH)).json()
        assert prop["body"] == proposta
        # apply atualiza a issue (corpo editado) + comenta a trilha
        r = await c.post(
            f"/executions/{run_id}/apply", headers=_AUTH, json={"body": "# Corpo final"}
        )
        assert r.status_code == 200 and r.json()["number"] == 7
    assert src.updated[2] == "# Corpo final"  # body aplicado via update_issue
    assert src.commented[0] == 7  # comentário de trilha


async def test_apply_requires_body() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    async with _console(store, issues=_FakeIssues([]), default_repo="acme/app") as c:
        r = await c.post(f"/executions/{run_id}/apply", headers=_AUTH, json={"body": "  "})
        assert r.status_code == 400


async def test_refine_engine_enqueues_run() -> None:
    store = InMemoryStore()
    async with _console(store, default_repo="acme/app") as c:
        r = await c.post("/issues/180/refine-engine", headers=_AUTH)
        assert r.status_code == 200
        run = store._runs[r.json()["run_id"]]
        assert run.agent == "refine" and run.issue_id == "180" and run.repo == "acme/app"


class _FakeRefineProvider:
    """Fake da porta IssueProvider p/ o `process_refine_tick` (Trilha P): get_issue canônico +
    update_issue (grava `updated` p/ o auto-apply do DoR) + create_issue (gate needs-human)."""

    def __init__(self, body: str = "corpo da issue") -> None:
        self._body = body

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        return Ok(Issue(id=id, title=f"issue #{id.number}", body=self._body))

    async def update_issue(
        self, id: IssueId, *, title: str, body: str
    ) -> Result[None, Error]:
        self.updated: tuple[int, str, str] = (id.number, title, body)
        return Ok(None)

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        self.created: tuple[str, str] = (title, body)
        return Ok(IssueRef(id=IssueId.github(workspace, 999)))


async def test_process_refine_tick_drives_engine_reading_issue() -> None:
    store = InMemoryStore()
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="180", agent="refine", idempotency_key="k"
    )
    run, _ = await store.insert_run_if_absent(ev, _T0)
    engine = StubEngine(
        [
            EngineEvent(EngineEventKind.MESSAGE, text="PROPOSTA: Contexto…"),
            EngineEvent(EngineEventKind.FINISHED),
        ]
    )
    github = _FakeRefineProvider(body="rate limit por IP")  # fornece get_issue canônico
    await process_refine_tick(
        engine, store, github, tenant="acme", chat_id="c", now=lambda: _T0
    )
    # motor iniciado com prompt de refino que injeta o corpo da issue (contexto real)
    assert engine.started and "Refine a issue #180" in engine.started[0].prompt
    assert "rate limit por IP" in engine.started[0].prompt
    # eventos do motor viraram feed ao vivo (session_event)
    events = await store.session_events(run.id, 0, 10)
    assert any(e.kind == "message" for e in events)


_DOR_BODY = (
    "===ISSUE-INICIO===\n## Contexto\nx\n## Escopo\ny\n"
    "## Critérios de aceite\n- [ ] faz z\n## DoD\n- [ ] pronto\n===ISSUE-FIM==="
)


def _refine_engine() -> StubEngine:
    return StubEngine(
        [
            EngineEvent(EngineEventKind.MESSAGE, text=_DOR_BODY),
            EngineEvent(EngineEventKind.FINISHED),
        ]
    )


async def test_refine_auto_apply_dor_no_free_normal() -> None:
    # régua de autonomia: um DoR que PASSOU no gate aplica SOZINHO na issue (free/normal).
    store = InMemoryStore()
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="287", agent="refine", idempotency_key="k"
    )
    await store.insert_run_if_absent(ev, _T0)
    github = _FakeRefineProvider(body="corpo antigo")
    await process_refine_tick(
        _refine_engine(), store, github, tenant="acme", chat_id="c", now=lambda: _T0,
        auto_apply_dor=True,
    )
    assert hasattr(github, "updated")  # update_issue foi chamado
    assert "Critérios de aceite" in github.updated[2]  # o corpo refinado foi gravado


async def test_refine_careful_nao_auto_aplica() -> None:
    # careful (auto_apply_dor=False): NÃO aplica sozinho — fica proposta p/ OK humano.
    store = InMemoryStore()
    ev = GithubEvent(
        tenant="acme", repo="acme/app", issue_id="287", agent="refine", idempotency_key="k2"
    )
    await store.insert_run_if_absent(ev, _T0)
    github = _FakeRefineProvider(body="corpo antigo")
    await process_refine_tick(
        _refine_engine(), store, github, tenant="acme", chat_id="c", now=lambda: _T0,
        auto_apply_dor=False,
    )
    assert not hasattr(github, "updated")  # não aplicou nada


async def test_requires_auth() -> None:
    store = InMemoryStore()
    await _seed(store)
    async with _client(store) as c:
        assert (await c.get("/executions")).status_code == 401
        assert (await c.get("/executions", headers=_AUTH)).status_code == 200


async def test_list_and_detail() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    session = await store.create_session("acme", run_id, Engine.CLAUDE_CODE, _T0)
    await store.set_native_session(session.id, "nat-1", _T0)
    await store.create_interaction(
        "acme", run_id, InteractionKind.DECISION, "Redis ou DB?", ["Redis", "DB"], _T0
    )
    async with _client(store) as c:
        listing = (await c.get("/executions", headers=_AUTH)).json()
        assert [e["id"] for e in listing["executions"]] == [run_id]
        detail = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        assert detail["execution"]["repo"] == "acme/app"
        assert detail["sessions"][0]["native_session_id"] == "nat-1"
        assert detail["interactions"][0]["prompt"] == "Redis ou DB?"


async def test_list_marks_live_from_hub() -> None:
    # Um run com sessão interativa viva (rastreada pelo hub) fica state="queued" na máquina de
    # estados, mas a listagem deve marcá-lo live=True p/ a UI mostrar "ao vivo" em vez de "queued".
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()
    async with _client_hub(store, hub) as c:
        antes = (await c.get("/executions", headers=_AUTH)).json()["executions"]
        assert antes[0]["live"] is False  # sem sessão → não é "ao vivo"
        hub.open(run_id)
        depois = (await c.get("/executions", headers=_AUTH)).json()["executions"]
        assert depois[0]["live"] is True  # sessão viva → "ao vivo"


async def test_tenant_isolation_returns_404() -> None:
    store = InMemoryStore()
    other = await _seed(store, tenant="other", key="k2")  # run de outra empresa
    async with _client(store) as c:  # console é do tenant "acme"
        assert (await c.get(f"/executions/{other}", headers=_AUTH)).status_code == 404
        assert (await c.post(f"/executions/{other}/cancel", headers=_AUTH)).status_code == 404


async def test_cancel_and_retry_change_state() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    async with _client(store) as c:
        cancelled = await c.post(f"/executions/{run_id}/cancel", headers=_AUTH)
        assert cancelled.json()["state"] == str(RunState.FAILED)
        assert store._runs[run_id].state is RunState.FAILED
        retried = await c.post(f"/executions/{run_id}/retry", headers=_AUTH)
        assert retried.json()["state"] == str(RunState.QUEUED)
        assert store._runs[run_id].state is RunState.QUEUED
        assert store._runs[run_id].attempt == 1


async def test_session_events_store_filters_by_after_id() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    e1 = await store.append_session_event("acme", run_id, "message", _T0, text="oi")
    await store.append_session_event("acme", run_id, "tool_call", _T0, tool="Bash")
    novos = await store.session_events(run_id, e1.id, 100)  # só o que veio depois do e1
    assert [e.kind for e in novos] == ["tool_call"]


async def test_events_endpoint_auth_and_isolation() -> None:
    # Auth/isolamento retornam ANTES de abrir o stream (seguro no ASGITransport). O streaming em si
    # (backlog + live) é validado via uvicorn real no E2E Docker — ASGITransport não encerra SSE.
    store = InMemoryStore()
    run_id = await _seed(store)
    other = await _seed(store, tenant="other", key="k2")
    async with _client(store) as c:
        assert (await c.get(f"/executions/{run_id}/events")).status_code == 401  # sem token
        assert (await c.get(f"/executions/{other}/events", headers=_AUTH)).status_code == 404


async def test_answer_interaction_from_console() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    it = await store.create_interaction("acme", run_id, InteractionKind.QUESTION, "qual?", [], _T0)
    path = f"/interactions/{it.id}/answer"
    async with _client(store) as c:
        assert (await c.post(path, json={"answer": "x"})).status_code == 401  # sem token
        assert (await c.post(path, headers=_AUTH, json={"answer": " "})).status_code == 400  # vazio
        ausente = await c.post("/interactions/9999/answer", headers=_AUTH, json={"answer": "x"})
        assert ausente.status_code == 404
        ok = await c.post(path, headers=_AUTH, json={"answer": "Redis"})
        assert ok.status_code == 200
        assert ok.json() == {"id": it.id, "accepted": True, "status": "answered"}
        segunda = (await c.post(path, headers=_AUTH, json={"answer": "DB"})).json()
        assert segunda["accepted"] is False  # 1ª resposta válida vence (§6)
    answered = await store.get_interaction(it.id)
    assert answered is not None and answered.answer == "Redis"


def _client_hub(store: InMemoryStore, hub: SessionHub) -> httpx.AsyncClient:
    app = build_console(store, tenant="acme", token=_TOKEN, hub=hub)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_steer_requires_live_session() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()
    async with _client_hub(store, hub) as c:
        semvivo = await c.post(f"/executions/{run_id}/message", headers=_AUTH, json={"text": "oi"})
        assert semvivo.status_code == 409  # sessão não está viva
        live = hub.open(run_id)
        ok = await c.post(f"/executions/{run_id}/message", headers=_AUTH, json={"text": "muda X"})
        assert ok.status_code == 200
        assert await live.next_input() == "muda X"


async def test_steer_starts_session_on_demand() -> None:
    # Sem sessão viva + driver interativo disponível: a mensagem ABRE a sessão
    # (liga o co-piloto) usando o texto como prompt inicial, em vez de 409.
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()
    calls: list[tuple[int, str]] = []

    async def fake_start(run: Run, text: str) -> bool:
        calls.append((run.id, text))
        return True

    app = build_console(store, tenant="acme", token=_TOKEN, hub=hub, start_session=fake_start)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        r = await c.post(
            f"/executions/{run_id}/message", headers=_AUTH, json={"text": "começa aí"}
        )
        assert r.status_code == 202
        assert r.json().get("started") is True
    assert calls == [(run_id, "começa aí")]


async def test_steer_on_demand_blocked_returns_409() -> None:
    # Driver recusa (ex.: run ocupado pelo ciclo automático) -> 409, não abre 2 motores.
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()

    async def fake_start(run: Run, text: str) -> bool:
        return False

    app = build_console(store, tenant="acme", token=_TOKEN, hub=hub, start_session=fake_start)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        r = await c.post(f"/executions/{run_id}/message", headers=_AUTH, json={"text": "oi"})
        assert r.status_code == 409


async def test_interrupt_live_session() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()
    live = hub.open(run_id)
    async with _client_hub(store, hub) as c:
        r = await c.post(f"/executions/{run_id}/interrupt", headers=_AUTH)
        assert r.status_code == 200
    assert live.interrupt_requested is True


async def test_end_live_session() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    hub = SessionHub()
    async with _client_hub(store, hub) as c:
        semvivo = await c.post(f"/executions/{run_id}/end", headers=_AUTH)
        assert semvivo.status_code == 409  # sem sessão viva
        live = hub.open(run_id)
        r = await c.post(f"/executions/{run_id}/end", headers=_AUTH)
        assert r.status_code == 200
    assert live.ended is True


async def test_answer_resolves_tool_approval() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    it = await store.create_interaction(
        "acme", run_id, InteractionKind.APPROVAL, "Aprovar Bash?", ["aprovar", "negar"], _T0
    )
    hub = SessionHub()
    live = hub.open(run_id)
    fut = live.request_approval(it.id)
    async with _client_hub(store, hub) as c:
        r = await c.post(f"/interactions/{it.id}/answer", headers=_AUTH, json={"answer": "aprovar"})
        assert r.status_code == 200
    assert fut.done() and fut.result() is True  # can_use_tool acordado com allow


async def test_answer_interaction_tenant_isolation() -> None:
    store = InMemoryStore()
    other_run = await _seed(store, tenant="other", key="k2")
    it = await store.create_interaction("other", other_run, InteractionKind.QUESTION, "q", [], _T0)
    async with _client(store) as c:  # console é do tenant acme
        resp = await c.post(f"/interactions/{it.id}/answer", headers=_AUTH, json={"answer": "x"})
        assert resp.status_code == 404


async def test_pending_interactions_and_terminal() -> None:
    store = InMemoryStore()
    run_id = await _seed(store)
    await store.create_interaction(
        "acme", run_id, InteractionKind.QUESTION, "qual?", [], _T0
    )
    app = build_console(store, tenant="acme", token=_TOKEN, ttyd_base="https://term.acme/")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        pend = (await c.get("/interactions", headers=_AUTH)).json()
        assert len(pend["interactions"]) == 1
        term = (await c.get(f"/executions/{run_id}/terminal", headers=_AUTH)).json()
        # anexa na tmux POR-RUN via ?arg=<sessão> (ttyd -a url-arg)
        assert term["terminal_url"] == f"https://term.acme/?arg=roboto-run-{run_id}"


# ─── catálogo de modelos ao vivo (trilha O) ───
from roboto.app.live_accounts import LiveAccounts  # noqa: E402
from roboto.app.model_catalog import OPENROUTER_MODELS_URL  # noqa: E402
from roboto.llm.providers import (  # noqa: E402
    ProviderAccount,
    ProviderKind,
    default_openrouter_account,
    merge_accounts,
)


def _live_accounts(store: InMemoryStore, *extras: ProviderAccount) -> LiveAccounts:
    registry = merge_accounts(default_openrouter_account("or-key"), extras)
    return LiveAccounts(store, lambda: _T0, registry, [])


async def test_models_catalog_busca_openrouter_e_usa_cache() -> None:
    store = InMemoryStore()
    calls: list[str] = []

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        calls.append(url)
        if "openrouter" in url:
            return 200, {"data": [{"id": "qwen/qwen3-coder"}, {"id": "z-ai/glm-4.6"}]}
        return 404, {}

    app = build_console(
        store, tenant="acme", token=_TOKEN,
        live_accounts=_live_accounts(store), model_catalog_get=fake_get,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        data = (await c.get("/models/catalog", headers=_AUTH)).json()
        assert data["catalog"]["openrouter"] == ["qwen/qwen3-coder", "z-ai/glm-4.6"]
        assert "anthropic" not in data["catalog"]  # só OpenRouter default → sem conta Anthropic
        # 2ª chamada vem do cache (TTL): não busca de novo
        again = (await c.get("/models/catalog", headers=_AUTH)).json()
        assert again["catalog"]["openrouter"] == ["qwen/qwen3-coder", "z-ai/glm-4.6"]
        assert calls.count(OPENROUTER_MODELS_URL) == 1


async def test_models_catalog_anthropic_api_key_entra_subscription_nao() -> None:
    store = InMemoryStore()

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        if "anthropic" in url:
            assert headers["x-api-key"] == "sk-ant-xyz"  # usa a chave crua (server-side)
            return 200, {"data": [{"id": "claude-opus-4-8"}]}
        return 200, {"data": [{"id": "openai/gpt-5"}]}  # openrouter

    anthropic = ProviderAccount(id="an", kind=ProviderKind.ANTHROPIC_API, api_key="sk-ant-xyz")
    app = build_console(
        store, tenant="acme", token=_TOKEN,
        live_accounts=_live_accounts(store, anthropic), model_catalog_get=fake_get,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        data = (await c.get("/models/catalog", headers=_AUTH)).json()
        assert data["catalog"]["anthropic"] == ["claude-opus-4-8"]
        assert data["catalog"]["openrouter"] == ["openai/gpt-5"]


async def test_models_catalog_subscription_so_nao_busca_anthropic() -> None:
    store = InMemoryStore()

    async def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        assert "anthropic" not in url  # assinatura (oauth) não serve o endpoint de catálogo
        return 200, {"data": [{"id": "qwen/qwen3-coder"}]}

    sub = ProviderAccount(id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="oauth-x")
    app = build_console(
        store, tenant="acme", token=_TOKEN,
        live_accounts=_live_accounts(store, sub), model_catalog_get=fake_get,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        data = (await c.get("/models/catalog", headers=_AUTH)).json()
        assert "anthropic" not in data["catalog"]  # cai no curado do front
        assert data["catalog"]["openrouter"] == ["qwen/qwen3-coder"]


async def test_models_catalog_sem_live_accounts_vazio_e_exige_auth() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        assert (await c.get("/models/catalog")).status_code == 401
        data = (await c.get("/models/catalog", headers=_AUTH)).json()
        assert data == {"catalog": {}}


# --- allowlist do secret-scan (H, #455): GET/POST/DELETE + 400 quando vazio ----------------------
from roboto.app.live_secret_allowlist import LiveSecretAllowlist  # noqa: E402

_FB = "AIza" + "C" * 35  # Firebase Web API key de formato válido (pública por design)


def _client_allowlist(store: InMemoryStore) -> httpx.AsyncClient:
    al = LiveSecretAllowlist(store, lambda: _T0, [])
    app = build_console(store, tenant="acme", token=_TOKEN, live_secret_allowlist=al)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_secret_allowlist_get_post_delete_fluxo_e_redacao() -> None:
    store = InMemoryStore()
    async with _client_allowlist(store) as c:
        assert (await c.get("/secret-allowlist")).status_code == 401  # exige auth
        assert (await c.get("/secret-allowlist", headers=_AUTH)).json() == {"allowlist": []}
        # POST com valor público → entra, mas vem REDIGIDO (nunca o literal inteiro)
        r = await c.post(
            "/secret-allowlist", headers=_AUTH,
            json={"value": _FB, "note": "Firebase Web key — pública"},
        )
        assert r.status_code == 200
        items = r.json()["allowlist"]
        assert len(items) == 1
        assert _FB not in str(items[0]["value_redacted"]) and items[0]["has_value"] is True
        entry_id = items[0]["id"]
        # DELETE pelo id → lista volta a vazia
        d = await c.delete(f"/secret-allowlist/{entry_id}", headers=_AUTH)
        assert d.status_code == 200 and d.json() == {"allowlist": []}


async def test_secret_allowlist_post_sem_value_nem_path_da_400() -> None:
    store = InMemoryStore()
    async with _client_allowlist(store) as c:
        r = await c.post("/secret-allowlist", headers=_AUTH, json={"note": "sem alvo"})
        assert r.status_code == 400
        assert "valor" in r.json()["error"].lower() or "caminho" in r.json()["error"].lower()


async def test_secret_allowlist_indisponivel_sem_motor_409() -> None:
    store = InMemoryStore()
    async with _client(store) as c:  # build_console sem live_secret_allowlist
        assert (await c.get("/secret-allowlist", headers=_AUTH)).status_code == 409


async def _seed_blocked(store: InMemoryStore, path: str) -> int:
    """Run FAILED com evento de bloqueio do secret-scan carregando ``path`` (#455)."""
    from roboto.app.secret_scan import SECRET_PATHS_MARKER

    run_id = await _seed(store, key="blk")
    await store.append_session_event(
        "acme", run_id, "message", _T0,
        text=(
            "🔒 secret-scan bloqueou o push: possível segredo no diff — GitHub token [ghp_…***] "
            f"em {path}. {SECRET_PATHS_MARKER}{path}"
        ),
        author="system",
    )
    await store.set_state(run_id, RunState.FAILED, _T0)
    return run_id


async def test_run_detail_expoe_secret_paths() -> None:
    store = InMemoryStore()
    run_id = await _seed_blocked(store, "src/lib/firebase.ts")
    async with _client(store) as c:
        body = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
        assert body["secret_blocked"] is True
        assert body["secret_paths"] == ["src/lib/firebase.ts"]


async def test_liberar_falso_positivo_allowlist_por_caminho_evento_reenfileira() -> None:
    store = InMemoryStore()
    al = LiveSecretAllowlist(store, lambda: _T0, [])
    run_id = await _seed_blocked(store, "src/lib/firebase.ts")
    app = build_console(store, tenant="acme", token=_TOKEN, live_secret_allowlist=al)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        r = await c.post(f"/executions/{run_id}/allow-secret", headers=_AUTH)
        assert r.status_code == 200 and r.json()["state"] == str(RunState.QUEUED)
    # (a) allowlist ganhou uma entrada POR CAMINHO (nunca por valor cru)
    snap = al.snapshot()
    assert len(snap) == 1 and snap[0]["path"] == "src/lib/firebase.ts"
    assert snap[0]["has_value"] is False and "falso-positivo" in str(snap[0]["note"])
    # (b) emitiu o evento 🔓 na timeline (item da conversa, author human)
    events = await store.session_events(run_id, 0, 50)
    liberado = next(e for e in events if e.text.startswith("🔓"))
    assert "src/lib/firebase.ts" in liberado.text and liberado.author == "human"
    # (c) re-enfileirou (attempt+1) e manteve o override one-time
    assert store._runs[run_id].state is RunState.QUEUED  # type: ignore[attr-defined]
    assert await store.is_secret_allowed(run_id) is True


async def test_secret_blocked_false_apos_liberar_mesmo_run_falhando_de_novo() -> None:
    # regressão (#455): o evento `🔒 bloqueou` é append-only. Se o re-run falhava por OUTRO motivo
    # (ex.: OAuth), secret_blocked voltava true e o balão reaparecia → operador liberava em loop pro
    # mesmo arquivo. Depois de liberado (override durável), nunca mais oferece.
    store = InMemoryStore()
    al = LiveSecretAllowlist(store, lambda: _T0, [])
    run_id = await _seed_blocked(store, "src/lib/firebase.ts")
    app = build_console(store, tenant="acme", token=_TOKEN, live_secret_allowlist=al)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        await c.post(f"/executions/{run_id}/allow-secret", headers=_AUTH)
        # re-run falha de novo por outro motivo → FAILED, com o bloqueio ainda no histórico
        await store.set_state(run_id, RunState.FAILED, _T0)
        body = (await c.get(f"/executions/{run_id}", headers=_AUTH)).json()
    assert body["secret_blocked"] is False  # já liberado → NÃO oferece de novo


async def test_liberar_sem_motor_com_caminhos_degrada_409() -> None:
    # paths barrados + allowlist indisponível (sem motor) → 409 claro, sem crashar.
    store = InMemoryStore()
    run_id = await _seed_blocked(store, "src/lib/firebase.ts")
    async with _client(store) as c:  # build_console sem live_secret_allowlist
        r = await c.post(f"/executions/{run_id}/allow-secret", headers=_AUTH)
        assert r.status_code == 409 and "allowlist" in r.json()["error"]


# --- VS Code web (code-server, #455): GET /vscode + POST start/stop (degrade sem docker) ----------
from roboto.app import vscode_control  # noqa: E402


async def test_vscode_get_shape_e_auth() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        assert (await c.get("/vscode")).status_code == 401  # exige auth
        body = (await c.get("/vscode", headers=_AUTH)).json()
        assert set(body) == {"running", "url"}  # sempre {running, url}
        assert isinstance(body["running"], bool) and body["url"]


async def test_vscode_start_stop_degradam_sem_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    # sem docker no container → os handlers devolvem 500 com o motivo (NÃO crasham).
    def boom(*_a: object, **_k: object) -> tuple[int, str]:
        raise FileNotFoundError

    monkeypatch.setattr(vscode_control.subprocess, "run", boom)
    store = InMemoryStore()
    async with _client(store) as c:
        r = await c.post("/vscode/start", headers=_AUTH)
        assert r.status_code == 500 and "docker" in r.json()["error"].lower()
        r2 = await c.post("/vscode/stop", headers=_AUTH)
        assert r2.status_code == 500
        # sem token → 401
        assert (await c.post("/vscode/start")).status_code == 401


# --- card do motor à prova de erro + roteamento visível (#455) ------------------------------------
from starlette.applications import Starlette  # noqa: E402

from roboto.app.live_models import LiveModels  # noqa: E402
from roboto.llm.openrouter import OpenRouterGateway  # noqa: E402


def _live_models(store: InMemoryStore, *extras: ProviderAccount) -> LiveModels:
    registry = merge_accounts(default_openrouter_account("or-key"), extras)
    return LiveModels(store, OpenRouterGateway("k"), lambda: _T0, {}, accounts=registry)


def _models_app(store: InMemoryStore, *extras: ProviderAccount) -> Starlette:
    return build_console(
        store, tenant="acme", token=_TOKEN, live_models=_live_models(store, *extras)
    )


async def test_models_get_inclui_engine_accounts_e_routing() -> None:
    store = InMemoryStore()
    sub = ProviderAccount(
        id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, label="Claude Max", oauth_token="oat"
    )
    app = _models_app(store, sub)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        stages = (await c.get("/models", headers=_AUTH)).json()["stages"]
        eng = next(s for s in stages if s["key"] == "ROBOTO_ENGINE_MODEL")
        assert eng["is_engine"] is True
        # contas capazes de motor entram no dropdown (assinatura Claude + OpenRouter/ccr)
        ids = {a["id"] for a in eng["engine_accounts"]}
        assert "max" in ids and "openrouter" in ids
        assert eng["routing"]  # tem rótulo de roteamento (etapa de motor)
        # etapa de gateway segue com a forma antiga (sem engine_accounts/routing)
        cheap = next(s for s in stages if s["key"] == "CHEAP_MODEL")
        assert "engine_accounts" not in cheap and "routing" not in cheap


async def test_models_put_bloqueia_prefixo_sem_conta_e_modelo_vazio() -> None:
    store = InMemoryStore()
    sub = ProviderAccount(
        id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, label="Claude Max", oauth_token="oat"
    )
    app = _models_app(store, sub)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # 'max,' (modelo vazio após a vírgula) → 400 com a dica do exemplo
        r = await c.put("/models", json={"ROBOTO_ENGINE_MODEL": "max,"}, headers=_AUTH)
        assert r.status_code == 400 and "depois da vírgula" in r.json()["error"]
        # prefixo que não é conta de motor → 400
        r = await c.put("/models", json={"ROBOTO_ENGINE_MODEL": "naoexiste,sonnet"}, headers=_AUTH)
        assert r.status_code == 400 and "não existe ou não é conta de motor" in r.json()["error"]
        # nada foi persistido (validação ANTES de aplicar)
        assert "ROBOTO_ENGINE_MODEL" not in (await store.get_app_config())


async def test_models_put_aceita_conta_valida_e_modelo_de_gateway() -> None:
    store = InMemoryStore()
    sub = ProviderAccount(
        id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, label="Claude Max", oauth_token="oat"
    )
    app = _models_app(store, sub)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://console"
    ) as c:
        # conta de motor válida com modelo → ok + roteamento mostra a assinatura
        r = await c.put("/models", json={"ROBOTO_ENGINE_MODEL": "max,sonnet"}, headers=_AUTH)
        assert r.status_code == 200
        eng = next(s for s in r.json()["stages"] if s["key"] == "ROBOTO_ENGINE_MODEL")
        assert "assinatura Claude" in str(eng["routing"]) and "sonnet" in str(eng["routing"])
        assert (await store.get_app_config())["ROBOTO_ENGINE_MODEL"] == "max,sonnet"
        # modelo de gateway puro (sem vírgula) segue permitido
        r = await c.put(
            "/models", json={"ROBOTO_ENGINE_MODEL": "qwen/qwen3-coder"}, headers=_AUTH
        )
        assert r.status_code == 200


async def test_executions_list_resolve_parent_issue_do_pr() -> None:
    # #455: review/correct têm issue_id = nº do PR → o /executions resolve a issue-MÃE (quem abriu o
    # PR via execution_pr) p/ o mapa agrupar sob ela, não num "#PR" solto.
    store = InMemoryStore()
    impl, _ = await store.insert_run_if_absent(
        GithubEvent(
            tenant="acme", repo="acme/app", issue_id="625", agent="impl", idempotency_key="impl625"
        ),
        _T0,
    )
    await store.set_execution_pr(impl.id, 644, "https://gh/acme/app/pull/644", "diff", _T0)
    review, _ = await store.insert_run_if_absent(
        GithubEvent(
            tenant="acme", repo="acme/app", issue_id="644", agent="review", idempotency_key="rev644"
        ),
        _T0,
    )
    async with _client(store) as c:
        items = (await c.get("/executions", headers=_AUTH)).json()["executions"]
    by_id = {it["id"]: it for it in items}
    assert by_id[review.id]["parent_issue"] == "625"  # review do PR 644 → issue-mãe 625
    assert by_id[impl.id].get("parent_issue") is None  # run normal não ganha parent


async def test_execution_prs_bulk() -> None:
    store = InMemoryStore()
    def _ev(iid: str, key: str) -> GithubEvent:
        return GithubEvent(
            tenant="acme", repo="acme/app", issue_id=iid, agent="impl", idempotency_key=key
        )

    r1, _ = await store.insert_run_if_absent(_ev("1", "a"), _T0)
    r2, _ = await store.insert_run_if_absent(_ev("2", "b"), _T0)
    await store.set_execution_pr(r1.id, 10, "u", "d", _T0)
    prs = await store.execution_prs([r1.id, r2.id, 999])
    assert set(prs) == {r1.id} and prs[r1.id].number == 10


# --- auto-update (#501): /update + /update/approve ---


async def test_update_get_sem_proposta() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.get("/update", headers=_AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["current_version"], str) and body["current_version"]
    assert body["proposal"] is None and body["approved"] is None


async def test_update_get_expoe_proposta() -> None:
    store = InMemoryStore()
    await store.set_app_config(
        {"UPDATE_PROPOSAL": json.dumps({"version": "0.2.0", "breaking": False})}, _T0
    )
    async with _client(store) as c:
        resp = await c.get("/update", headers=_AUTH)
    assert resp.json()["proposal"]["version"] == "0.2.0"


async def test_update_approve_sem_proposta_409() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.post("/update/approve", headers=_AUTH, json={})
    assert resp.status_code == 409


async def test_update_approve_persiste() -> None:
    store = InMemoryStore()
    await store.set_app_config(
        {"UPDATE_PROPOSAL": json.dumps({"version": "0.2.0", "image_digest": "sha256:x"})}, _T0
    )
    async with _client(store) as c:
        resp = await c.post("/update/approve", headers=_AUTH, json={"version": "0.2.0"})
    assert resp.status_code == 200
    gravado = json.loads((await store.get_app_config())["UPDATE_APPROVED"])
    assert gravado["version"] == "0.2.0" and gravado["image_digest"] == "sha256:x"


async def test_update_approve_versao_divergente_409() -> None:
    store = InMemoryStore()
    await store.set_app_config({"UPDATE_PROPOSAL": json.dumps({"version": "0.2.0"})}, _T0)
    async with _client(store) as c:
        resp = await c.post("/update/approve", headers=_AUTH, json={"version": "9.9.9"})
    assert resp.status_code == 409
    assert "UPDATE_APPROVED" not in await store.get_app_config()


async def test_update_set_canal_e_token() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.put(
            "/update", headers=_AUTH, json={"channel": "beta", "ghcr_pull_token": "ghp_x"}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["channel"] == "beta" and body["pull_token_set"] is True
    cfg = await store.get_app_config()
    assert cfg["ROBOTO_RELEASE_CHANNEL"] == "beta" and cfg["GHCR_PULL_TOKEN"] == "ghp_x"


async def test_update_set_canal_invalido_400() -> None:
    store = InMemoryStore()
    async with _client(store) as c:
        resp = await c.put("/update", headers=_AUTH, json={"channel": "nightly"})
    assert resp.status_code == 400
