"""Auditoria determinística de docs (Tier 2 da skill demote-docs): regex calibradas, sem LLM.

O foco é a CALIBRAÇÃO (anti-falso-positivo), validada no roboto: "TODO <substantivo>" pt-BR,
`(#N)` proveniência, domain_terms. Falso-positivo destrói a confiança na skill.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from roboto.app.doc_audit import (
    DocAuditConfig,
    SmellKind,
    load_config,
    scan_repo,
    scan_text,
)


def _kinds(smells) -> set[SmellKind]:  # type: ignore[no-untyped-def]
    return {s.kind for s in smells}


def test_todo_marker_calibrado_pt_br() -> None:
    # TODO só como TODO:/TODO( ; "TODO <substantivo>" pt-BR (="cada/tudo") NÃO é smell.
    assert SmellKind.todo_marker in _kinds(scan_text("- TODO: refatorar isto", "d.md"))
    assert SmellKind.todo_marker in _kinds(scan_text("ver TODO(joao) aqui", "d.md"))
    assert scan_text("roda o strip em TODO commit", "d.md") == []  # pt-BR "todo commit"
    assert scan_text("descobre TODO o setup do repo", "d.md") == []  # pt-BR "todo o setup"
    assert scan_text("isso afeta todo mundo", "d.md") == []  # minúsculo


def test_fixme_hack_xxx_sao_marcados() -> None:
    assert SmellKind.todo_marker in _kinds(scan_text("# FIXME: quebra no boot", "d.md"))
    assert SmellKind.todo_marker in _kinds(scan_text("gambiarra HACK aqui", "d.md"))


def test_pr_status_vivo_sim_proveniencia_nao() -> None:
    # status VIVO é smell; `(#N)` inline de proveniência NÃO (é rastreabilidade atemporal).
    assert SmellKind.pr_status_vivo in _kinds(scan_text("o PR #45 aguardando merge", "d.md"))
    assert SmellKind.pr_status_vivo in _kinds(scan_text("aguardando aprovação do review", "d.md"))
    assert scan_text("Watchdog não mata quem já entregou (#485).", "d.md") == []
    assert scan_text("Custo por fase: `llm_call.tier` (#221).", "d.md") == []


def test_changelog_e_progresso() -> None:
    assert SmellKind.changelog in _kinds(scan_text("## Changelog", "d.md"))
    assert SmellKind.changelog in _kinds(scan_text("### Histórico de mudanças", "d.md"))
    assert SmellKind.progresso in _kinds(scan_text("estamos migrando pro provider novo", "d.md"))
    # "Histórico de decisões" (ADR) NÃO é changelog de mudanças
    assert scan_text("## Histórico de decisões", "d.md") == []


def test_domain_terms_descarta_o_hit() -> None:
    # se "work in progress" fosse termo de domínio (Lean), não marca. (exemplo do mecanismo)
    txt = "o board controla work in progress por coluna"
    assert SmellKind.progresso in _kinds(scan_text(txt, "d.md"))
    assert scan_text(txt, "d.md", domain_terms=frozenset({"work in progress"})) == []


def test_data_stale_só_com_now_e_acima_do_limiar() -> None:
    txt = "Última revisão: 2026-06-01"
    # sem now → não checa freshness
    assert scan_text(txt, "d.md") == []
    # now 2026-12-23, 205 dias depois, limiar 180 → stale
    smells = scan_text(txt, "d.md", now=date(2026, 12, 23), stale_after_days=180)
    assert SmellKind.data_stale in _kinds(smells)
    # dentro do limiar → não marca
    assert scan_text(txt, "d.md", now=date(2026, 7, 1), stale_after_days=180) == []


def test_snapshot_progresso_doc_level() -> None:
    # #11: tabela densa de ✅/🟡/❌ + frase de corte-no-tempo = o doc INTEIRO é snapshot.
    doc = "O que está no sistema hoje:\n" + "\n".join(f"| D{i} | ✅ |" for i in range(10))
    assert SmellKind.snapshot_progresso in _kinds(scan_text(doc, "status.md"))
    # poucos marcadores → não é snapshot
    assert scan_text("estado: ✅ ✅ pronto", "d.md") == []
    # muitos marcadores MAS sem frase de snapshot → não marca (anti-falso-positivo)
    so_marcadores = "\n".join("- ✅ item" for _ in range(10))
    assert SmellKind.snapshot_progresso not in _kinds(scan_text(so_marcadores, "d.md"))


def test_stale_default_agora_90_dias() -> None:
    # default baixou p/ 90 (status apodrece em semanas): >90 dias → stale no default
    txt = "Última revisão: 2026-09-01"
    assert SmellKind.data_stale in _kinds(scan_text(txt, "d.md", now=date(2026, 12, 23)))


def test_load_config_default_e_yaml(tmp_path: Path) -> None:
    assert load_config(str(tmp_path)) == DocAuditConfig()  # sem .docaudit.yml → default
    (tmp_path / ".docaudit.yml").write_text(
        "domain_terms: [WIP, PoC]\nagent_index: AGENTS.md\nstale_after_days: 45\n"
        "snapshot_markers_min: 12\n"
    )
    cfg = load_config(str(tmp_path))
    assert cfg.domain_terms == frozenset({"WIP", "PoC"}) and cfg.stale_after_days == 45
    assert cfg.snapshot_markers_min == 12


def test_scan_repo_le_glob_e_agrega(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sujo.md").write_text("## Changelog\nestamos migrando\nTODO: x\n")
    (tmp_path / "docs" / "limpo.md").write_text("Estado atual: o sistema faz X. (#485)\n")
    (tmp_path / "AGENTS.md").write_text("regras do repo, nada transitório\n")
    por_doc = scan_repo(str(tmp_path))
    assert "docs/sujo.md" in por_doc and len(por_doc["docs/sujo.md"]) == 3
    assert "docs/limpo.md" not in por_doc  # `(#485)` é proveniência, não smell
    assert "AGENTS.md" not in por_doc
