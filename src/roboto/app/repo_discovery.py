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

import asyncio
import json
import re
from dataclasses import dataclass, field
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


# --- convenção de COMMIT (ler do repo, não cravar) -------------------------------------------

# tipos do Conventional Commits (default quando o repo estende config-conventional ou não declara).
_CONVENTIONAL_TYPES = (
    "feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert",
)
_COMMITLINT_FILES = (
    "commitlint.config.js", "commitlint.config.cjs", "commitlint.config.mjs",
    "commitlint.config.ts", ".commitlintrc", ".commitlintrc.js", ".commitlintrc.cjs",
    ".commitlintrc.json", ".commitlintrc.yaml", ".commitlintrc.yml",
)
# type-enum num config JSON/YAML: ``'type-enum': [2, 'always', ['feat','fix',…]]`` — pega a lista.
_TYPE_ENUM = re.compile(r"type-enum[\"']?\s*[:=].*?\[[^\]]*\[([^\]]*)\]", re.DOTALL)


@dataclass(frozen=True)
class CommitConvention:
    enforced: bool  # o repo DECLARA uma convenção (commitlint presente)?
    types: list[str] = field(default_factory=list)  # tipos permitidos (vazio = não enumera)


def discover_commit_convention(workdir: str) -> CommitConvention:
    """Convenção de commit DECLARADA pelo repo-alvo (commitlint). ``enforced`` = há config;
    ``types`` = tipos permitidos se o config os enumera (senão o default Conventional). Sem config
    → não enforced (o fleet mantém Conventional como default seguro, sem AFIRMAR que o repo exige).
    Determinístico: lê arquivos; não executa JS."""
    root = Path(workdir)
    found_cfg = next((f for f in _COMMITLINT_FILES if (root / f).is_file()), "")
    # package.json pode ter a chave "commitlint" (config embutido).
    pkg_has = False
    types: list[str] = []
    try:
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        if isinstance(pkg, dict) and "commitlint" in pkg:
            pkg_has = True
            cl = pkg["commitlint"]
            rules = cl.get("rules", {}) if isinstance(cl, dict) else {}
            enum = rules.get("type-enum")
            if isinstance(enum, list) and enum and isinstance(enum[-1], list):
                types = [str(t) for t in enum[-1]]
    except Exception:  # noqa: BLE001 — sem package.json/JSON válido → ignora
        pass
    if not types and found_cfg and found_cfg.endswith((".json", ".yaml", ".yml", ".commitlintrc")):
        try:
            m = _TYPE_ENUM.search((root / found_cfg).read_text(errors="replace"))
            if m:
                types = [t.strip().strip("'\"") for t in m.group(1).split(",") if t.strip()]
        except OSError:
            pass
    enforced = bool(found_cfg or pkg_has)
    # enforced sem enumerar tipos → assume os do Conventional (config-conventional é o extends).
    if enforced and not types:
        types = list(_CONVENTIONAL_TYPES)
    return CommitConvention(enforced=enforced, types=types)


def commit_convention_hint(conv: CommitConvention) -> str:
    """Dica pro prompt de geração de título/commit. Se o repo enumera tipos, LISTA-OS (o motor
    cumpre o commitlint do repo de 1ª). Sem convenção declarada → Conventional (default). Curto."""
    if conv.enforced and conv.types:
        return (
            "CONVENÇÃO DE COMMIT DO REPO (commitlint — o título vira a mensagem, cumpra): "
            f"tipos permitidos = {', '.join(conv.types)}. Formato `tipo(escopo): descrição`."
        )
    return "Título em Conventional Commits (`tipo(escopo): descrição`; ex.: feat/fix/docs/chore)."


def safe_commit_type(conv: CommitConvention, preferred: str = "fix") -> str:
    """Tipo de commit VÁLIDO no repo p/ mensagens cravadas do fleet (ex.: o commit do correct). Usa
    ``preferred`` se o repo o permite (ou não enumera); senão o 1º tipo permitido. Nunca inventa um
    tipo que o commitlint do repo rejeitaria."""
    if not conv.types or preferred in conv.types:
        return preferred
    return conv.types[0]


# --- política de DOC (ler do repo, não empurrar "no doc") -------------------------------------

# scripts/arquivos que sinalizam que o repo TEM um gate de documentação (doc-sync, doc-guard…).
_DOC_GATE_SCRIPT = re.compile(r"doc[\-_:]?(sync|guard|check|lint)|docs[\-_:]?(check|lint)", re.I)
_DOC_SKILL = re.compile(r"\bdoc", re.I)


@dataclass(frozen=True)
class DocPolicy:
    enforced: bool  # o repo tem um gate/skill de doc → o fleet deve ATUALIZAR doc conforme ele?
    hint: str = ""  # bloco pro prompt de impl


def discover_doc_policy(
    workdir: str, repo_skills: list[DiscoveredSkill] | None = None
) -> DocPolicy:
    """O repo-alvo IMPÕE documentação (gate doc-sync/doc-guard, skill de doc, ou script docs:check)?
    Se SIM, o impl NÃO deve empurrar "não precisa de doc" — deve seguir o gate do repo. Se não há
    sinal, mantém a política enxuta (não caçar convenção de doc). Determinístico."""
    root = Path(workdir)
    has_gate = False
    try:
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
        has_gate = any(_DOC_GATE_SCRIPT.search(name) for name in scripts)
    except Exception:  # noqa: BLE001
        pass
    skills = repo_skills if repo_skills is not None else discover_repo_skills(str(root))
    has_doc_skill = any(_DOC_SKILL.search(s.name) for s in skills)
    # gate via CI/script dedicado: MUITOS repos (o nosso incluso) impõem doc-in-sync por WORKFLOW
    # (.github/workflows/doc-guard.yml) ou SCRIPT (scripts/doc_guard.py), não por package.json. Sem
    # isto o `enforced` dava falso-negativo e o gate determinístico de doc nunca disparava (#485).
    has_ci_gate = False
    wf = root / ".github" / "workflows"
    if wf.is_dir():
        has_ci_gate = any(_DOC_GATE_SCRIPT.search(p.name) for p in wf.iterdir() if p.is_file())
    if not has_ci_gate and (root / "scripts").is_dir():
        has_ci_gate = any(
            _DOC_GATE_SCRIPT.search(p.name) for p in (root / "scripts").iterdir() if p.is_file()
        )
    enforced = has_gate or has_doc_skill or has_ci_gate
    if enforced:
        como = (
            "o gate de doc do repo (doc-sync)"
            if (has_gate or has_ci_gate)
            else "a skill de doc do repo"
        )
        hint = (
            f"DOC DO REPO: este repo IMPÕE documentação via {como} — se você mudou rota/regra/"
            "domínio, ATUALIZE a doc que ele exige (siga o AGENTS.md do repo); não pule a doc."
        )
    else:
        hint = (
            "doc-in-sync: atualize doc SÓ se mudou uma regra/domínio; código que segue o padrão "
            "existente não precisa de doc nova (não gaste turnos caçando onde documentar)."
        )
    return DocPolicy(enforced=enforced, hint=hint)


def doc_in_sync_missing(changed: list[str], pr_title: str) -> bool:
    """Espelha a regra genérica de doc-in-sync: o diff mexeu em CÓDIGO (fonte não-teste) SEM tocar
    nenhuma DOC (`.md` ou sob `docs/`) e o título NÃO tem `[skip-docs]`. Determinístico, sem LLM —
    o harness usa p/ barrar o PR que o doc-guard do repo reprovaria ANTES do push (#485). Escape
    consciente = `[skip-docs]` no título (mesma válvula do guard do repo)."""
    if "[skip-docs]" in pr_title:
        return False

    def _is_doc(f: str) -> bool:
        return f.endswith(".md") or f.startswith("docs/") or "/docs/" in f

    def _is_test(f: str) -> bool:
        base = f.rsplit("/", 1)[-1]
        return base.startswith("test_") or "/tests/" in f or ".test." in base or ".spec." in base

    code = [f for f in changed if not _is_doc(f) and not _is_test(f)]
    docs = [f for f in changed if _is_doc(f)]
    return bool(code) and not docs


# --- PR template do repo (o PR do fleet deve seguir o padrão do repo) -------------------------

# lugares canônicos do template de PR (GitHub/GitLab). O 1º que existir manda.
_PR_TEMPLATE_PATHS = (
    ".github/PULL_REQUEST_TEMPLATE.md", ".github/pull_request_template.md",
    ".gitlab/merge_request_templates/Default.md", "docs/PULL_REQUEST_TEMPLATE.md",
    "PULL_REQUEST_TEMPLATE.md",
)


def discover_pr_template(workdir: str, *, max_chars: int = 4000) -> str:
    """Template de PR que o repo-alvo versiona (`.github/PULL_REQUEST_TEMPLATE.md` etc.). O PR do
    fleet deve seguir o padrão do repo (checklist/seções que o time espera). Vazio se o repo não tem
    template. Capado por orçamento. Determinístico."""
    root = Path(workdir)
    for rel in _PR_TEMPLATE_PATHS:
        path = root / rel
        try:
            content = path.read_text(errors="replace").strip()
        except OSError:
            continue
        if content:
            return content[:max_chars].rstrip()
    return ""


# --- STACK poliglota (repo_profile é JS-only; aqui cobre Python/Go/Rust) ----------------------

# (linguagem, arquivo-manifesto, comandos típicos de check) — o fleet DESCOBRE a stack do repo em
# vez de assumir JS. Comandos são o DEFAULT da toolchain; o repo pode sobrescrever via scripts.
_STACKS = (
    ("js", "package.json", ""),  # tratado pelo repo_profile (scripts reais do package.json)
    ("python", "pyproject.toml", "ruff check . ; pytest -q ; mypy ."),
    ("python", "setup.py", "pytest -q"),
    ("python", "requirements.txt", "pytest -q"),
    ("go", "go.mod", "go vet ./... ; go test ./... ; go build ./..."),
    ("rust", "Cargo.toml", "cargo clippy ; cargo test ; cargo build"),
)


def discover_stack(workdir: str) -> list[str]:
    """Linguagens/ecossistemas que o repo-alvo declara (por manifesto), dedup e em ordem estável.
    Multi-stack (monorepo poliglota) devolve várias. Vazio = nenhum manifesto conhecido."""
    root = Path(workdir)
    out: list[str] = []
    for lang, manifest, _cmds in _STACKS:
        if (root / manifest).is_file() and lang not in out:
            out.append(lang)
    return out


def polyglot_profile_block(workdir: str) -> str:
    """Bloco de perfil p/ stacks NÃO-JS (Python/Go/Rust) — o `repo_profile.build_repo_profile` é
    JS-only e deixava esses repos sem o perfil de operação no prompt. Lista a stack + os comandos
    típicos de check da toolchain. Vazio p/ repo só-JS (repo_profile cobre) ou sem stack."""
    root = Path(workdir)
    linhas: list[str] = []
    seen: set[str] = set()
    for lang, manifest, cmds in _STACKS:
        if lang == "js" or lang in seen or not (root / manifest).is_file() or not cmds:
            continue
        seen.add(lang)
        linhas.append(f"- {lang} ({manifest}): checks típicos → `{cmds}` (confirme no repo).")
    if not linhas:
        return ""
    return "PERFIL DE STACK (não-JS, descoberto do repo — rode os checks reais do repo):\n" + \
        "\n".join(linhas)


# --- MONOREPO: enumeração de workspaces -------------------------------------------------------

_PNPM_WS_PKG = re.compile(r"^\s*-\s*['\"]?([^'\"\n]+)['\"]?\s*$", re.MULTILINE)


def discover_workspaces(workdir: str) -> list[str]:
    """Pacotes de um MONOREPO (globs de workspace), de pnpm-workspace.yaml OU package.json
    "workspaces" OU a presença de nx.json/turbo.json. Devolve os GLOBS declarados (ex.: `apps/*`,
    `packages/*`), dedup/ordenado. Vazio = não é monorepo (ou single-package). Determinístico."""
    root = Path(workdir)
    globs: list[str] = []
    pnpm = root / "pnpm-workspace.yaml"
    if pnpm.is_file():
        try:
            txt = pnpm.read_text(errors="replace")
            body = txt.split("packages:", 1)[1] if "packages:" in txt else ""
            globs += [g.strip() for g in _PNPM_WS_PKG.findall(body) if g.strip()]
        except OSError:
            pass
    try:
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        ws = pkg.get("workspaces") if isinstance(pkg, dict) else None
        if isinstance(ws, dict):
            ws = ws.get("packages")
        if isinstance(ws, list):
            globs += [str(g) for g in ws]
    except Exception:  # noqa: BLE001
        pass
    # nx/turbo sem globs explícitos: sinaliza monorepo (o enumerador fino fica pro futuro).
    if not globs and (root / "nx.json").is_file():
        globs.append("(nx workspace)")
    if not globs and (root / "turbo.json").is_file():
        globs.append("(turbo workspace)")
    out: list[str] = []
    for g in globs:
        if g not in out:
            out.append(g)
    return out


# --- MONOREPO: ferramenta + comando AFETADO (rodar só o que o PR mexe) ------------------------

def monorepo_tool(workdir: str) -> str:
    """Ferramenta de monorepo DECLARADA pelo repo: "turbo" | "nx" | "pnpm" | "" (nenhuma). Turbo/Nx
    têm precedência (sabem calcular 'affected'); pnpm-workspace é o fallback (filtro por -F).
    Determinístico, por arquivo de config."""
    root = Path(workdir)
    if (root / "turbo.json").is_file():
        return "turbo"
    if (root / "nx.json").is_file():
        return "nx"
    if (root / "pnpm-workspace.yaml").is_file() or discover_workspaces(str(root)):
        return "pnpm"
    return ""


def affected_gate_command(tool: str, gate: str, base: str) -> str:
    """Comando que roda o ``gate`` (lint/test/…) SÓ nos pacotes AFETADOS pelo diff vs ``base`` — a
    prática que a pesquisa validou (nx affected / turbo --affected / pnpm -F '...[base]'). Reduz o
    CI local ao subconjunto do PR. ATENÇÃO: clone SHALLOW quebra o 'affected' (trata tudo como
    mudado) — o chamador deve garantir histórico git suficiente. "" se a ferramenta não suporta."""
    if tool == "turbo":
        return f"TURBO_SCM_BASE={base} pnpm exec turbo run {gate} --affected"
    if tool == "nx":
        return f"pnpm exec nx affected -t {gate} --base={base} --head=HEAD"
    if tool == "pnpm":
        return f"pnpm -F '...[{base}]' -r {gate}"
    return ""


# --- DEPLOY / RELEASE: como o repo libera versão -----------------------------------------------

# (sinal no filesystem, nome da ferramenta) — o fleet NÃO deve editar à mão o que a ferramenta de
# release gerencia (version/CHANGELOG/tags); descobre quem manda e avisa o motor.
_RELEASE_SIGNALS = (
    ("release-please-config.json", "release-please"),
    (".release-please-manifest.json", "release-please"),
    (".changeset", "changesets"),
    (".releaserc", "semantic-release"),
    (".releaserc.json", "semantic-release"),
    ("release.config.js", "semantic-release"),
)


@dataclass(frozen=True)
class ReleasePolicy:
    tool: str  # "release-please" | "changesets" | "semantic-release" | "" (nenhum detectado)
    hint: str = ""


def discover_release(
    workdir: str, repo_skills: list[DiscoveredSkill] | None = None
) -> ReleasePolicy:
    """Ferramenta de RELEASE/deploy que o repo usa (release-please/changesets/semantic-release, ou
    uma skill `release` do repo). Se detectada, o fleet NÃO deve editar version/CHANGELOG/tags à
    mão — isso é da ferramenta. Vazio se nada detectado. Determinístico."""
    root = Path(workdir)
    tool = ""
    for sig, name in _RELEASE_SIGNALS:
        if (root / sig).exists():
            tool = name
            break
    if not tool:
        skills = repo_skills if repo_skills is not None else discover_repo_skills(str(root))
        if any(s.name.strip().lower() == "release" for s in skills):
            tool = "skill:release"
    if not tool:
        return ReleasePolicy(tool="")
    hint = (
        f"RELEASE DO REPO: o repo gerencia versão/release via `{tool}` — NÃO edite version, "
        "CHANGELOG nem crie tags à mão; a ferramenta/fluxo do repo cuida disso."
    )
    return ReleasePolicy(tool=tool, hint=hint)


# --- CODEOWNERS: quem revisa ------------------------------------------------------------------

_CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
_OWNER = re.compile(r"(@[\w/-]+|[\w.+-]+@[\w.-]+)")


def discover_codeowners(workdir: str) -> list[str]:
    """Donos declarados no CODEOWNERS do repo (logins @org/time ou e-mails), dedup/ordem de
    aparição. Alimenta 'quem revisa' no PR do fleet. Vazio se não há CODEOWNERS. Determinístico."""
    root = Path(workdir)
    for rel in _CODEOWNERS_PATHS:
        path = root / rel
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        owners: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for owner in _OWNER.findall(stripped):
                if owner not in owners:
                    owners.append(owner)
        if owners:
            return owners
    return []


# --- BRANCH PROTECTION: o que o merge EXIGE ----------------------------------------------------


def required_checks_from_protection(protection: dict[str, object]) -> list[str]:
    """Contextos de status-check OBRIGATÓRIOS p/ mergear, extraídos do JSON de branch-protection do
    GitHub (`required_status_checks.contexts`/`checks[].context`). PURO/testável — o fetch via API
    é do chamador. Saber o que o merge EXIGE deixa o fleet garantir esses checks antes de fechar."""
    rsc = protection.get("required_status_checks") if isinstance(protection, dict) else None
    if not isinstance(rsc, dict):
        return []
    out: list[str] = []
    for ctx in rsc.get("contexts", []) or []:
        if isinstance(ctx, str) and ctx not in out:
            out.append(ctx)
    for chk in rsc.get("checks", []) or []:
        ctx = chk.get("context") if isinstance(chk, dict) else None
        if isinstance(ctx, str) and ctx not in out:
            out.append(ctx)
    return out


async def fetch_required_checks(repo: str, base: str) -> list[str]:
    """Checks OBRIGATÓRIOS p/ mergear a ``base`` do ``repo`` (GitHub), via ``gh api`` (best-effort:
    sem gh/sem permissão/sem proteção → ``[]``, nunca levanta). Deixa o fleet SABER o que o merge
    exige — surfa no PR. Parsing puro em ``required_checks_from_protection`` (testado)."""
    try:
        async with asyncio.timeout(15.0):
            proc = await asyncio.create_subprocess_exec(
                "gh", "api", f"repos/{repo}/branches/{base}/protection",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await proc.communicate()
        if (proc.returncode or 1) != 0:
            return []
        return required_checks_from_protection(json.loads(out.decode(errors="replace")))
    except Exception:  # noqa: BLE001 — best-effort: proteção é informativa, nunca derruba o ciclo
        return []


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
