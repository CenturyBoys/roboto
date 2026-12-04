"""AiderEngine — partes puras (resolução de modelo/provider + argv) + identidade. Sem o binário."""

from __future__ import annotations

from roboto.engines.aider import AiderEngine, build_aider_argv, resolve_aider_target
from roboto.llm.providers import (
    ProviderAccount,
    ProviderKind,
    default_openrouter_account,
    merge_accounts,
)
from roboto.orchestrator.model import Engine


def _accounts() -> dict[str, ProviderAccount]:
    return merge_accounts(
        default_openrouter_account("or-key"),
        [
            ProviderAccount(id="anthropic", kind=ProviderKind.ANTHROPIC_API, api_key="an-key"),
            ProviderAccount(id="max", kind=ProviderKind.ANTHROPIC_SUBSCRIPTION, oauth_token="t"),
        ],
    )


def test_identidade() -> None:
    assert AiderEngine().engine is Engine.AIDER


def test_openrouter_vira_prefixo_litellm_mesmo_llm() -> None:
    # "openrouter,qwen/…" → "openrouter/qwen/…" (litellm) + env: mesmo LLM do gateway, sem subs
    t = resolve_aider_target("openrouter,qwen/qwen3-coder", _accounts())
    assert t.model == "openrouter/qwen/qwen3-coder"
    assert t.env == {"OPENROUTER_API_KEY": "or-key"}


def test_sem_prefixo_cai_na_conta_default() -> None:
    t = resolve_aider_target("qwen/qwen3-coder", _accounts())
    assert t.model == "openrouter/qwen/qwen3-coder"
    assert t.env == {"OPENROUTER_API_KEY": "or-key"}


def test_anthropic_api_prefixa_e_seta_key() -> None:
    t = resolve_aider_target("anthropic,claude-sonnet-4-6", _accounts())
    assert t.model == "anthropic/claude-sonnet-4-6"
    assert t.env == {"ANTHROPIC_API_KEY": "an-key"}


def test_assinatura_nao_serve_aider() -> None:
    # Aider é API-based; conta de assinatura não se aplica → devolve o ref cru, sem env
    t = resolve_aider_target("max,claude-sonnet-4-6", _accounts())
    assert t.model == "max,claude-sonnet-4-6"
    assert t.env == {}


def test_argv_full_auto() -> None:
    argv = build_aider_argv(model="openrouter/qwen/qwen3-coder", workdir="/work/o/r")
    assert argv[0] == "aider"
    assert "--yes-always" in argv and "--no-stream" in argv
    assert argv[argv.index("--model") + 1] == "openrouter/qwen/qwen3-coder"


def test_argv_sem_modelo_omite_flag() -> None:
    assert "--model" not in build_aider_argv(model="", workdir="/w")
