"""Auto-refresh do token de assinatura — parse do credentials.json (puro, sem I/O do daemon)."""

from __future__ import annotations

import json
from pathlib import Path

from roboto.app.token_sync import read_oauth_token


def _write(p: Path, obj: object) -> str:
    p.write_text(json.dumps(obj))
    return str(p)


def test_le_access_token(tmp_path: Path) -> None:
    f = _write(tmp_path / "c.json", {"claudeAiOauth": {"accessToken": "sk-ant-oat01-ABC", "x": 1}})
    assert read_oauth_token(f) == "sk-ant-oat01-ABC"


def test_arquivo_ausente_vazio() -> None:
    assert read_oauth_token("/nao/existe/c.json") == ""


def test_json_invalido_vazio(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{nao é json")
    assert read_oauth_token(str(p)) == ""


def test_sem_campo_vazio(tmp_path: Path) -> None:
    assert read_oauth_token(_write(tmp_path / "c.json", {"outro": {}})) == ""
    assert read_oauth_token(_write(tmp_path / "d.json", {"claudeAiOauth": {}})) == ""


def test_token_de_formato_estranho_vazio(tmp_path: Path) -> None:
    # só aceita sk-ant-* (evita gravar lixo como se fosse token)
    f = _write(tmp_path / "c.json", {"claudeAiOauth": {"accessToken": "qualquer-coisa"}})
    assert read_oauth_token(f) == ""
