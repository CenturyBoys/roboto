"""Carregamento de config a partir do ambiente (determinístico, mapa injetado)."""

from __future__ import annotations

from roboto.app.compose import build_adapters
from roboto.config import load_config
from roboto.result import Err, Ok

_FULL = {
    "ROBOTO_TENANT": "acme",
    "DATABASE_URL": "postgresql://u:p@localhost:5432/roboto",
    "ROBOTO_DEFAULT_REPO": "acme/app",
    "GITHUB_APP_ID": "123",
    "GITHUB_APP_PRIVATE_KEY": "-----BEGIN-----\\nABC\\n-----END-----",
    "GITHUB_APP_INSTALLATION_ID": "789",
    "GITHUB_WEBHOOK_SECRET": "whsec",
    "TELEGRAM_BOT_TOKEN": "000:AAA",
    "TELEGRAM_ALLOWLIST": "111, 222 ,,333",
    "OPENROUTER_API_KEY": "sk-or-x",
    "STT_API_KEY": "sk-y",
}


def test_load_full_env() -> None:
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    cfg = result.value
    assert cfg.tenant == "acme"
    assert cfg.default_repo == "acme/app"
    assert cfg.lease_seconds == 300
    assert cfg.telegram.allowlist == frozenset({"111", "222", "333"})  # strip + descarta vazios
    assert "\n" in cfg.github.private_key  # \n escapado vira newline real


def test_missing_required_lists_them() -> None:
    partial = {"ROBOTO_TENANT": "acme"}
    result = load_config(partial)
    assert isinstance(result, Err)
    assert result.error.kind == "config"
    assert "DATABASE_URL" in result.error.message
    assert "OPENROUTER_API_KEY" in result.error.message


def _pat_env() -> dict[str, str]:
    """Modo PAT: sem GitHub App, só um token para git + API."""
    base = {k: v for k, v in _FULL.items() if not k.startswith("GITHUB_APP")}
    base.pop("GITHUB_WEBHOOK_SECRET", None)
    base["GITHUB_API_TOKEN"] = "github_pat_xxx"
    return base


def test_pat_mode_is_valid_without_app() -> None:
    result = load_config(_pat_env())
    assert isinstance(result, Ok)
    assert result.value.github.api_token == "github_pat_xxx"
    assert result.value.github.app_id == ""


def test_code_intel_default_on_and_toggle() -> None:
    on = load_config(_FULL)
    assert isinstance(on, Ok)
    assert on.value.code_intel is True  # default ligado (F)
    off = load_config({**_FULL, "ROBOTO_CODE_INTEL": "0"})
    assert isinstance(off, Ok)
    assert off.value.code_intel is False


def test_repos_defaults_to_default_repo() -> None:
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    assert result.value.repos == frozenset({"acme/app"})  # vazio -> só o default


def test_repos_list_parsed() -> None:
    result = load_config({**_FULL, "ROBOTO_REPOS": "acme/app, acme/api ,acme/web"})
    assert isinstance(result, Ok)
    assert result.value.repos == frozenset({"acme/app", "acme/api", "acme/web"})


def test_repo_bases_default_vazio() -> None:
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    assert dict(result.value.repo_bases) == {}  # sem ROBOTO_REPO_BASES → mapa vazio (usa global)


def test_repo_bases_parsed_por_repo() -> None:
    # #331: backend→main, frontend→develop; o repo tem "/" → split no ÚLTIMO ":".
    result = load_config({**_FULL, "ROBOTO_REPO_BASES": "org/backend:main, org/frontend:develop"})
    assert isinstance(result, Ok)
    assert dict(result.value.repo_bases) == {"org/backend": "main", "org/frontend": "develop"}


def test_repo_bases_ignora_malformado() -> None:
    from roboto.config import _parse_repo_bases

    # sem ":", repo/base vazios → ignorados; entrada boa no meio sobrevive
    assert _parse_repo_bases("lixo, org/a:, :develop, org/b:stable") == {"org/b": "stable"}


def test_repo_models_parsed_separador_ponto_virgula() -> None:
    # #331 p2: o id de modelo TEM vírgula ("xama,claude-sonnet-4-6") → separador de entradas é ';'.
    result = load_config(
        {**_FULL, "ROBOTO_REPO_MODELS": "org/be:qwen/qwen3-coder;org/fe:xama,claude-sonnet-4-6"}
    )
    assert isinstance(result, Ok)
    assert dict(result.value.repo_models) == {
        "org/be": "qwen/qwen3-coder",
        "org/fe": "xama,claude-sonnet-4-6",  # vírgula do prefixo de conta preservada
    }


def test_repo_personas_parsed() -> None:
    result = load_config({**_FULL, "ROBOTO_REPO_PERSONAS": "org/fe:dev frontend sênior;org/be:1"})
    assert isinstance(result, Ok)
    assert dict(result.value.repo_personas) == {"org/fe": "dev frontend sênior", "org/be": "1"}


def test_repo_models_default_vazio() -> None:
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    assert dict(result.value.repo_models) == {} and dict(result.value.repo_personas) == {}


def test_issue_provider_default_github() -> None:
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    assert result.value.issue_provider == "github"  # default = comportamento de hoje


def test_issue_provider_from_env() -> None:
    result = load_config({**_FULL, "ROBOTO_ISSUE_PROVIDER": "native"})
    assert isinstance(result, Ok)
    assert result.value.issue_provider == "native"


def test_gitlab_config_default_vazio() -> None:
    # sem env GitLab → defaults: token/webhook vazios, host = gitlab.com (forge não configurado).
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    gitlab = result.value.gitlab
    assert gitlab.token == ""
    assert gitlab.host == "https://gitlab.com"
    assert gitlab.webhook_token == ""


def test_gitlab_config_from_env() -> None:
    result = load_config(
        {
            **_FULL,
            "GITLAB_TOKEN": "glpat-xyz",
            "GITLAB_HOST": "https://gitlab.example.com",
            "GITLAB_WEBHOOK_TOKEN": "whook-secret",
        }
    )
    assert isinstance(result, Ok)
    gitlab = result.value.gitlab
    assert gitlab.token == "glpat-xyz"
    assert gitlab.host == "https://gitlab.example.com"
    assert gitlab.webhook_token == "whook-secret"


def test_active_forge_token_picks_gitlab_when_forge_gitlab() -> None:
    from roboto.config import active_forge_token

    result = load_config(
        {**_FULL, "ROBOTO_FORGE": "gitlab", "GITLAB_TOKEN": "glpat-xyz"}
    )
    assert isinstance(result, Ok)
    # forge=gitlab → usa o GITLAB_TOKEN p/ o clone/push, não o do GitHub.
    assert active_forge_token(result.value) == "glpat-xyz"


def test_active_forge_token_default_github_is_github_token() -> None:
    from roboto.config import active_forge_token

    env = _pat_env()  # modo PAT: GITHUB_API_TOKEN presente, forge default = github
    result = load_config(env)
    assert isinstance(result, Ok)
    cfg = result.value
    assert cfg.forge == "github"
    assert active_forge_token(cfg) == cfg.github.api_token  # inalterado


def test_no_github_auth_is_err() -> None:
    env = _pat_env()
    env.pop("GITHUB_API_TOKEN")
    result = load_config(env)
    assert isinstance(result, Err)
    assert "GITHUB_API_TOKEN" in result.error.message


def test_invalid_lease_is_err() -> None:
    result = load_config({**_FULL, "LEASE_SECONDS": "abc"})
    assert isinstance(result, Err)
    assert "LEASE_SECONDS" in result.error.message


def test_status_map_default_vazio() -> None:
    # ausente = {} (caminho default de hoje, intocado).
    result = load_config(_FULL)
    assert isinstance(result, Ok)
    be = result.value.issue_backends
    assert be.jira_status_map == {}
    assert be.monday_status_map == {}
    assert be.trello_status_map == {}
    assert be.monday_status_column == ""  # "" = usa default do adapter
    assert be.monday_body_column == ""


def test_jira_status_map_parsed_from_json() -> None:
    result = load_config({**_FULL, "JIRA_STATUS_MAP": '{"Em andamento":"in-progress"}'})
    assert isinstance(result, Ok)
    assert result.value.issue_backends.jira_status_map == {"Em andamento": "in-progress"}


def test_status_map_malformed_json_is_err() -> None:
    result = load_config({**_FULL, "JIRA_STATUS_MAP": "{nao é json"})
    assert isinstance(result, Err)
    assert "JIRA_STATUS_MAP" in result.error.message


def test_status_map_non_object_is_err() -> None:
    # JSON válido mas NÃO é um objeto string→string → Err (fail-fast).
    result = load_config({**_FULL, "MONDAY_STATUS_MAP": '["a","b"]'})
    assert isinstance(result, Err)
    assert "MONDAY_STATUS_MAP" in result.error.message


def test_status_map_non_string_value_is_err() -> None:
    result = load_config({**_FULL, "TRELLO_STATUS_MAP": '{"A":123}'})
    assert isinstance(result, Err)
    assert "TRELLO_STATUS_MAP" in result.error.message


def test_monday_column_envs_flow_through() -> None:
    result = load_config(
        {
            **_FULL,
            "MONDAY_STATUS_COLUMN": "status5",
            "MONDAY_LABELS_COLUMN": "tags_1",
            "MONDAY_PEOPLE_COLUMN": "person_2",
            "MONDAY_BODY_COLUMN": "long_text_3",
        }
    )
    assert isinstance(result, Ok)
    be = result.value.issue_backends
    assert be.monday_status_column == "status5"
    assert be.monday_labels_column == "tags_1"
    assert be.monday_people_column == "person_2"
    assert be.monday_body_column == "long_text_3"


def test_build_adapters_from_config() -> None:
    cfg = load_config(_FULL)
    assert isinstance(cfg, Ok)
    adapters = build_adapters(cfg.value)  # só construção, sem rede
    assert "create_issue" in adapters.router._handlers
    assert "telegram_notify" in adapters.router._handlers
    assert adapters.channel._tenant == "acme"
