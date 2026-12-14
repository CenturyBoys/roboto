"""Builder de URLs de display por forge (Trilha Q, Q6)."""

from __future__ import annotations

import pytest

from roboto.issues.forge_urls import issue_url, pr_url


def test_github_default_byte_identico() -> None:
    # INVARIANTE: github + host vazio == a string crava de hoje.
    assert pr_url("github", "org/app", 7) == "https://github.com/org/app/pull/7"
    assert issue_url("github", "org/app", 7) == "https://github.com/org/app/issues/7"


def test_gitlab_rotas_web() -> None:
    assert pr_url("gitlab", "grp/app", 7) == "https://gitlab.com/grp/app/-/merge_requests/7"
    assert issue_url("gitlab", "grp/app", 7) == "https://gitlab.com/grp/app/-/issues/7"


def test_host_override_github_enterprise() -> None:
    assert pr_url("github", "org/app", 7, host="ghe.acme.com") == (
        "https://ghe.acme.com/org/app/pull/7"
    )
    assert issue_url("github", "org/app", 7, host="ghe.acme.com") == (
        "https://ghe.acme.com/org/app/issues/7"
    )


def test_host_override_gitlab_self_managed() -> None:
    assert pr_url("gitlab", "grp/app", 7, host="gitlab.acme.com") == (
        "https://gitlab.acme.com/grp/app/-/merge_requests/7"
    )
    assert issue_url("gitlab", "grp/app", 7, host="gitlab.acme.com") == (
        "https://gitlab.acme.com/grp/app/-/issues/7"
    )


def test_host_com_esquema_nao_duplica() -> None:
    # config.forge_host / GITLAB_HOST podem carregar o https:// — não duplicar.
    assert pr_url("gitlab", "grp/app", 7, host="https://gitlab.acme.com") == (
        "https://gitlab.acme.com/grp/app/-/merge_requests/7"
    )
    assert issue_url("github", "org/app", 7, host="https://ghe.acme.com") == (
        "https://ghe.acme.com/org/app/issues/7"
    )
    # barra final no host não gera barra dupla.
    assert pr_url("gitlab", "grp/app", 7, host="https://gitlab.acme.com/") == (
        "https://gitlab.acme.com/grp/app/-/merge_requests/7"
    )


def test_forge_desconhecido_levanta() -> None:
    with pytest.raises(ValueError, match="forge desconhecido"):
        pr_url("bitbucket", "org/app", 7)
    with pytest.raises(ValueError, match="forge desconhecido"):
        issue_url("bitbucket", "org/app", 7)
