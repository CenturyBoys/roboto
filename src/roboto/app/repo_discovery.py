"""Discovery do repo-alvo (P0 agnosticismo): o fleet age como um DEV NOVO que chega no repo e
DESCOBRE as regras/ferramentas que precisa, em vez de cravar palpites. Começa pelas SKILLS que o
próprio repo define (`.claude/skills`, `.claude/commands`) — elas são "o jeito que aquele projeto
manda fazer as coisas" → têm PRECEDÊNCIA sobre as skills genéricas do roboto (superset = repo ∪
roboto, repo vence).

Dois mundos de motor:
- Claude Code (CLI): descobre skills NATIVAMENTE no cwd (`.claude/skills` do repo) + em
  `~/.claude/skills` (fleet). O fleet não escolhe — o motor ativa pela ``description``.
- Motores SEM progressive disclosure (aider/codex): não enxergam `.claude/skills`. Para eles, o
  fleet DESCOBRE as skills e ANUNCIA no prompt (``skills_prompt_block``) — repo primeiro.

Determinístico e testável: lê arquivos, parseia o frontmatter (name/description), sem LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# diretórios onde um repo versiona suas skills/comandos (convenção do Claude Code).
_SKILL_DIRS = (".claude/skills", ".claude/commands")
# frontmatter YAML no topo do SKILL.md / comando: ``--- ... ---``.
_FRONTMATTER = re.compile(r"^\s*---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_NAME = re.compile(r"^\s*name:\s*(.+?)\s*$", re.MULTILINE)
_DESC = re.compile(r"^\s*description:\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class DiscoveredSkill:
    name: str
    description: str
    source: str  # "repo" | "fleet"


def _parse_skill_file(path: Path, source: str) -> DiscoveredSkill | None:
    """Lê um SKILL.md/comando e extrai (name, description) do frontmatter. None se ilegível ou sem
    name. ``name`` cai pro nome do diretório/arquivo se o frontmatter não declarar."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    m = _FRONTMATTER.search(text)
    block = m.group(1) if m else ""
    name_m = _NAME.search(block)
    desc_m = _DESC.search(block)
    # name default: pasta da skill (…/<name>/SKILL.md) ou o próprio arquivo (…/<name>.md).
    default_name = path.parent.name if path.name.upper() == "SKILL.MD" else path.stem
    name = (name_m.group(1) if name_m else default_name).strip().strip("'\"")
    if not name:
        return None
    desc = (desc_m.group(1).strip().strip("'\"") if desc_m else "")
    return DiscoveredSkill(name=name, description=desc, source=source)


def discover_repo_skills(workdir: str) -> list[DiscoveredSkill]:
    """Skills/comandos que o REPO-ALVO versiona (`.claude/skills/<n>/SKILL.md`, `.claude/commands/
    <n>.md`). Ordenadas por nome (determinístico). Vazio se o repo não tem skills próprias."""
    root = Path(workdir)
    found: dict[str, DiscoveredSkill] = {}
    for rel in _SKILL_DIRS:
        base = root / rel
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            skill_md = entry / "SKILL.md" if entry.is_dir() else entry
            if skill_md.is_file() and skill_md.suffix.lower() == ".md":
                parsed = _parse_skill_file(skill_md, "repo")
                if parsed and parsed.name not in found:
                    found[parsed.name] = parsed
    return list(found.values())


def merge_skills(
    repo_skills: list[DiscoveredSkill], fleet_skills: list[DiscoveredSkill]
) -> list[DiscoveredSkill]:
    """PRECEDÊNCIA repo > roboto: as do repo primeiro; as do fleet entram só se o repo NÃO já tem
    uma skill de mesmo nome (fallback). Superset = repo ∪ (fleet \\ repo). Determinístico."""
    repo_names = {s.name.strip().lower() for s in repo_skills}
    fallback = [s for s in fleet_skills if s.name.strip().lower() not in repo_names]
    return [*repo_skills, *fallback]


def skills_prompt_block(skills: list[DiscoveredSkill], *, max_skills: int = 20) -> str:
    """Bloco de prompt que ANUNCIA as skills disponíveis (p/ motores SEM discovery nativo —
    aider/codex). Repo primeiro (precedência). O motor decide qual usar pela ``description`` — o
    fleet NÃO escolhe. Vazio se não há skills (não polui o prompt). Claude Code NÃO precisa disto
    (descobre nativo); use só p/ engines sem progressive disclosure."""
    if not skills:
        return ""
    linhas = [
        "SKILLS DISPONÍVEIS (procedimentos deste repo/fleet — use a que casar a tarefa; as do REPO "
        "têm precedência):"
    ]
    for s in skills[:max_skills]:
        tag = "repo" if s.source == "repo" else "fleet"
        desc = f" — {s.description}" if s.description else ""
        linhas.append(f"- [{tag}] {s.name}{desc}")
    return "\n".join(linhas)
