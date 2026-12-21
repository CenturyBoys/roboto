"""Risk-tiering determinístico (Trilha H — jev-guard)."""

from __future__ import annotations

from roboto.app.jev_guard import assess, files_from_diff


def test_sensitive_path_is_high_risk() -> None:
    r = assess(["src/db/migrations/0003_add.sql"])
    assert r.level == "alto" and r.escalate is True
    assert any("migrations" in m for m in r.reasons)


def test_ci_and_infra_are_high() -> None:
    assert assess([".github/workflows/ci.yml"]).level == "alto"
    assert assess(["infra/main.tf"]).level == "alto"
    assert assess(["Dockerfile"]).level == "alto"
    assert assess(["src/auth/login.py"]).level == "alto"


def test_wide_change_is_medium() -> None:
    files = [f"src/mod/f{i}.py" for i in range(9)]  # > limiar, nenhum sensível
    r = assess(files)
    assert r.level == "medio" and r.escalate is False
    assert "9 arquivos" in r.reasons[0]


def test_small_normal_change_is_low() -> None:
    r = assess(["src/util/strings.py", "tests/test_strings.py"])
    assert r.level == "baixo" and r.reasons == [] and r.escalate is False


def test_reasons_are_deduped() -> None:
    r = assess(["a/migrations/1.sql", "b/migrations/2.sql"])
    assert r.level == "alto"
    assert sum("migrations" in m for m in r.reasons) == 1  # motivo único


def test_files_from_diff_extracts_b_side() -> None:
    diff = (
        "diff --git a/src/x.py b/src/x.py\n+novo\n"
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n+ci\n"
    )
    files = files_from_diff(diff)
    assert files == ["src/x.py", ".github/workflows/ci.yml"]
    assert assess(files).level == "alto"  # pega o workflow via diff


def test_empty_diff_is_low() -> None:
    assert assess(files_from_diff("")).level == "baixo"


# --- sinais ARQUITETURAIS (#455): patch pequeno em contrato central = difícil ---


def test_contrato_central_patch_pequeno_e_alto() -> None:
    from roboto.app.jev_guard import architectural_signals
    # 1 arquivo só, mas é uma PORTA/contrato → alto (o agente tende a patchear a camada errada)
    r = assess(["src/roboto/issues/port.py"])
    assert r.level == "alto" and any("CONTRATO" in m for m in r.reasons)
    assert architectural_signals(["pkg/core/engine.py"])  # camada central


def test_schema_e_camada_central_sao_alto() -> None:
    assert assess(["packages/db/schema.sql"]).level == "alto"
    assert assess(["src/shared/base.ts"]).level == "alto"


def test_spread_de_camadas_e_alto() -> None:
    # toca 4+ top-level dirs distintos = atravessa camadas demais
    r = assess(["api/a.py", "web/b.ts", "core/c.py", "infra/d.py"])
    assert r.level == "alto"


def test_util_comum_segue_baixo() -> None:
    # util comum (não core/contract) com patch pequeno segue baixo (não floda)
    assert assess(["src/helpers/format.py"]).level == "baixo"


# --- fragmentação do diff (preditor de dificuldade #1, arXiv 2608.18280) ---


def _hunks(n: int, step: int = 10) -> str:
    # gera um unified diff com n hunks espaçados por `step` linhas
    out = ["diff --git a/f.py b/f.py", "--- a/f.py", "+++ b/f.py"]
    for i in range(n):
        ln = 1 + i * step
        out.append(f"@@ -{ln},1 +{ln},1 @@")
        out.append("-old")
        out.append("+new")
    return "\n".join(out)


def test_diff_fragmentation_muitos_hunks() -> None:
    from roboto.app.jev_guard import assess_diff, diff_fragmentation
    assert diff_fragmentation(_hunks(14, step=5))  # 14 hunks ≥ limiar → fragmentado
    assert assess_diff(_hunks(14, step=5)).level == "alto"


def test_diff_fragmentation_disperso_gap_grande() -> None:
    from roboto.app.jev_guard import diff_fragmentation
    # 7 hunks (moderado) muito espaçados (gap ~200) → disperso
    assert diff_fragmentation(_hunks(7, step=200))


def test_diff_fragmentation_patch_contiguo_nao_sinaliza() -> None:
    from roboto.app.jev_guard import assess_diff, diff_fragmentation
    # 3 hunks juntos = patch pequeno contíguo → não fragmentado, risco baixo
    assert diff_fragmentation(_hunks(3, step=5)) == []
    assert assess_diff(_hunks(3, step=5)).level == "baixo"
