"""Provisionamento do /work (clone dos repos-alvo) — partes puras, sem git/rede."""

from __future__ import annotations

import os

from roboto.app.workspace import _redact, clone_url, ensure_repo_cloned
from roboto.result import Ok


def test_clone_url_embute_token_x_access() -> None:
    url = clone_url("arenavalendo/main", "ghp_SEGREDO")
    assert url == "https://x-access-token:ghp_SEGREDO@github.com/arenavalendo/main.git"


def test_redact_remove_o_token() -> None:
    raw = "fatal: unable to access 'https://x-access-token:ghp_SEGREDO@github.com/...'"
    out = _redact(raw, "ghp_SEGREDO")
    assert "ghp_SEGREDO" not in out
    assert "***" in out


async def test_ja_clonado_e_noop(tmp_path: object) -> None:
    # cria <root>/owner/repo/.git → ensure deve devolver Ok sem clonar (idempotente)
    root = str(tmp_path)
    dest = os.path.join(root, "owner", "repo", ".git")
    os.makedirs(dest)
    res = await ensure_repo_cloned("owner/repo", token="t", workdir_root=root)
    assert isinstance(res, Ok)
    assert res.value.endswith("owner/repo")


async def test_sem_token_falha_claro(tmp_path: object) -> None:
    res = await ensure_repo_cloned("owner/repo", token="", workdir_root=str(tmp_path))
    assert not isinstance(res, Ok)
    assert "GITHUB_API_TOKEN" in res.error.message
