"""Discovery do repo-alvo: skills que o repo versiona (precedência repo>roboto) + bloco p/ motor."""

from __future__ import annotations

from pathlib import Path

from roboto.app.repo_discovery import (
    DiscoveredSkill,
    discover_repo_skills,
    merge_skills,
    skills_prompt_block,
)


def _skill(base: Path, name: str, desc: str) -> None:
    d = base / ".claude" / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\nallowed-tools: Bash(pnpm x)\n---\n\n# {name}\n"
    )


def test_discover_le_skills_do_repo(tmp_path: Path) -> None:
    _skill(tmp_path, "i18n-check", "Valida i18n: paridade dos locales e zero hardcoded.")
    _skill(tmp_path, "release", "Faz o release seguindo o fluxo do repo.")
    got = discover_repo_skills(str(tmp_path))
    nomes = {s.name for s in got}
    assert nomes == {"i18n-check", "release"}
    assert all(s.source == "repo" for s in got)
    i18n = next(s for s in got if s.name == "i18n-check")
    assert "paridade dos locales" in i18n.description


def test_discover_sem_claude_skills_vazio(tmp_path: Path) -> None:
    assert discover_repo_skills(str(tmp_path)) == []


def test_discover_le_comando_md_solto(tmp_path: Path) -> None:
    cmds = tmp_path / ".claude" / "commands"
    cmds.mkdir(parents=True)
    (cmds / "deploy.md").write_text(
        "---\nname: deploy\ndescription: Deploy do app.\n---\n# deploy\n"
    )
    got = discover_repo_skills(str(tmp_path))
    assert [s.name for s in got] == ["deploy"]


def test_merge_precedencia_repo_sobre_fleet() -> None:
    repo = [DiscoveredSkill("open-pr", "jeito do repo de abrir PR", "repo")]
    fleet = [
        DiscoveredSkill("open-pr", "jeito genérico do roboto", "fleet"),  # MESMO nome → repo vence
        DiscoveredSkill("refine-issue", "refina issue", "fleet"),  # só no fleet → fallback entra
    ]
    out = merge_skills(repo, fleet)
    nomes = [s.name for s in out]
    assert nomes == ["open-pr", "refine-issue"]
    assert out[0].source == "repo"  # a do repo venceu o empate
    assert out[0].description == "jeito do repo de abrir PR"


def test_skills_prompt_block_anuncia_repo_primeiro() -> None:
    skills = [
        DiscoveredSkill("i18n-check", "valida i18n", "repo"),
        DiscoveredSkill("refine-issue", "refina", "fleet"),
    ]
    bloco = skills_prompt_block(skills)
    assert "[repo] i18n-check — valida i18n" in bloco
    assert "[fleet] refine-issue" in bloco
    assert bloco.index("i18n-check") < bloco.index("refine-issue")  # repo primeiro


def test_skills_prompt_block_vazio_nao_polui() -> None:
    assert skills_prompt_block([]) == ""
