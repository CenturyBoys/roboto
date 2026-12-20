"""Discovery do repo-alvo: skills que o repo versiona (precedência repo>roboto) + bloco p/ motor."""

from __future__ import annotations

import json
from pathlib import Path

from roboto.app.repo_discovery import (
    CommitConvention,
    DiscoveredSkill,
    commit_convention_hint,
    discover_commit_convention,
    discover_doc_policy,
    discover_pr_template,
    discover_repo_skills,
    merge_skills,
    safe_commit_type,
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


# --- commit convention ---


def test_commit_convention_sem_commitlint_nao_enforced(tmp_path: Path) -> None:
    conv = discover_commit_convention(str(tmp_path))
    assert conv.enforced is False and conv.types == []


def test_commit_convention_commitlint_config_assume_conventional(tmp_path: Path) -> None:
    (tmp_path / "commitlint.config.js").write_text(
        "module.exports = { extends: ['@commitlint/config-conventional'] };"
    )
    conv = discover_commit_convention(str(tmp_path))
    assert conv.enforced is True and "feat" in conv.types and "fix" in conv.types


def test_commit_convention_le_type_enum_do_package_json(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({
        "commitlint": {"rules": {"type-enum": [2, "always", ["feature", "bugfix", "hotfix"]]}}
    }))
    conv = discover_commit_convention(str(tmp_path))
    assert conv.enforced is True and conv.types == ["feature", "bugfix", "hotfix"]


def test_safe_commit_type_respeita_tipos_do_repo() -> None:
    assert safe_commit_type(CommitConvention(True, ["feat", "fix"]), "fix") == "fix"  # permitido
    assert safe_commit_type(CommitConvention(True, ["feature", "bugfix"]), "fix") == "feature"  # 1º
    assert safe_commit_type(CommitConvention(False, []), "fix") == "fix"  # sem convenção


def test_commit_convention_hint() -> None:
    assert "feature" in commit_convention_hint(CommitConvention(True, ["feature", "bugfix"]))
    assert "Conventional" in commit_convention_hint(CommitConvention(False, []))


# --- doc policy ---


def test_doc_policy_sem_sinal_mantem_enxuta(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"}}))
    pol = discover_doc_policy(str(tmp_path))
    assert pol.enforced is False and "SÓ se mudou" in pol.hint


def test_doc_policy_gate_doc_sync_impoe_doc(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"doc-sync": "doc-guard"}}))
    pol = discover_doc_policy(str(tmp_path))
    assert pol.enforced is True and "IMPÕE" in pol.hint


def test_doc_policy_skill_de_doc_impoe(tmp_path: Path) -> None:
    pol = discover_doc_policy(
        str(tmp_path), repo_skills=[DiscoveredSkill("doc-check", "valida doc", "repo")]
    )
    assert pol.enforced is True


# --- PR template ---


def test_discover_pr_template_le_github(tmp_path: Path) -> None:
    gh = tmp_path / ".github"
    gh.mkdir()
    (gh / "PULL_REQUEST_TEMPLATE.md").write_text("## Checklist\n- [ ] testes\n- [ ] doc atualizada")
    tpl = discover_pr_template(str(tmp_path))
    assert "Checklist" in tpl and "testes" in tpl


def test_discover_pr_template_vazio_sem_template(tmp_path: Path) -> None:
    assert discover_pr_template(str(tmp_path)) == ""
