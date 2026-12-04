"""Gate seletivo de destrutivo na resolução: só fechar/editar/deletar issue (gh/git/rm) pede OK;
leitura e criação/comentário fluem. Detector PURO (sem SDK)."""

from __future__ import annotations

import pytest

from roboto.app.resolve_gate import is_destructive


@pytest.mark.parametrize(
    "cmd",
    [
        "gh issue close 449 --comment 'consolidada em #439'",
        "gh issue close 449 && gh issue close 450",  # lote num comando só
        "gh issue edit 441 --add-label needs-human:device",
        "gh issue delete 999",
        "gh pr close 446",
        "gh pr merge 444 --squash",
        "gh api -X DELETE repos/o/r/issues/comments/1",
        "gh api --method PATCH repos/o/r/issues/441 -f state=closed",
        "git push origin main --force",
        "git reset --hard HEAD~3",
        "rm -rf build/",
    ],
)
def test_destrutivo_pede_ok(cmd: str) -> None:
    destr, resumo = is_destructive("Bash", {"command": cmd})
    assert destr is True
    assert resumo  # resumo legível pro "vou rodar X — confirma?"


@pytest.mark.parametrize(
    "cmd",
    [
        "gh issue view 439 --json title,state",  # leitura
        "gh issue list --repo o/r --search needs-human",  # leitura
        "gh issue create --title 'QR canônica' --body ...",  # CRIAÇÃO flui
        "gh issue comment 439 --body 'decisão: concentrar em #439'",  # registrar flui
        "ls -la && cat docs/x.md",  # inspeção
        "git status",
        "git log --oneline -5",
    ],
)
def test_aditivo_e_leitura_fluem(cmd: str) -> None:
    destr, _ = is_destructive("Bash", {"command": cmd})
    assert destr is False


def test_so_bash_dispara_gate() -> None:
    # Read/Grep/Glob/WebSearch não passam pelo detector (não são Bash) → nunca gateados aqui
    assert is_destructive("Read", {"file_path": "/x"}) == (False, "")
    assert is_destructive("Grep", {"pattern": "rm -rf"}) == (False, "")
    assert is_destructive("Bash", {}) == (False, "")  # sem comando
