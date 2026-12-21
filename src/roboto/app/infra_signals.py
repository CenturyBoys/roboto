"""Assinaturas de um correct run que NÃO foi uma tentativa REAL de correção.

O cap de auto-correção conta TEIMOSIA (o motor corrigiu e mesmo assim não convergiu), não ruído. Um
run que morre no setup (worktree/disco/checkout) ANTES de corrigir, ou que só BATEU o próprio cap e
escalou (sem nunca corrigir), não pode gastar o cap — senão um bug de ambiente (ou a própria
escalada) trava o PR p/ sempre. Estes marcadores identificam esses runs pelo texto do evento de
falha, num SÓ lugar (usado pelo ciclo e pelo poller). (#455)
"""

import re

NAO_TENTATIVA_SINAIS = (
    # falha de INFRA (morreu no setup, antes de corrigir)
    "workspace isolado",        # "não preparei o workspace isolado: …"
    "already used by worktree",
    "usada por worktree",
    "No space left",
    "sem espaço",
    "git checkout falhou",
    # cap que bateu em si mesmo: a escalada NÃO é tentativa (senão o cap se auto-alimenta)
    "bound de correção",
)

# GATES/erros conhecidos cuja presença no texto define a ASSINATURA do erro (ordem = prioridade).
# Dois correct que falham no MESMO gate = teimosia; gates diferentes a cada tentativa = PROGRESSO.
_ERROR_GATES = (
    "doc-sync", "doc-guard", "check:i18n", "i18n", "typecheck", "tsc", "lint", "prettier",
    "biome", "format", "build", "test", "secret", "conflito", "merge",
)
# código de erro de ferramenta (TS2307, P2021, ESLint-ish) como assinatura de fallback.
_ERR_CODE = re.compile(r"\b([a-z]{1,5}\d{3,5})\b", re.IGNORECASE)


def correct_error_signature(text: str) -> str:
    """Assinatura DETERMINÍSTICA do motivo de uma falha de correct — p/ distinguir TEIMOSIA (mesmo
    erro) de PROGRESSO (erro novo a cada tentativa). Pega o 1º gate conhecido no texto; senão um
    código de erro de ferramenta; senão um resumo normalizado. Pura/testável."""
    low = (text or "").lower()
    for gate in _ERROR_GATES:
        if gate in low:
            return gate
    m = _ERR_CODE.search(low)
    if m:
        return m.group(1).lower()
    # último recurso: 1ª linha de erro normalizada (sem números/paths voláteis), curta.
    norm = re.sub(r"[0-9/\\]+", "", low).strip()
    return norm[:48]


def _is_infra(text: str, infra_markers: tuple[str, ...]) -> bool:
    low = (text or "").lower()
    return any(m.lower() in low for m in infra_markers)


def cap_streak(runs: list[tuple[str, str]], infra_markers: tuple[str, ...]) -> int:
    """Tentativas que CONTAM p/ o cap de correct = streak FINAL de falhas NÃO-infra com a MESMA
    assinatura de erro (#652). Reset quando: o correct mais recente NÃO falhou (DONE = progresso),
    OU a assinatura MUDOU (erro novo = progresso). Infra no meio é PULADA (não conta nem quebra).

    ``runs`` = (state, texto) por correct run, do mais ANTIGO ao mais NOVO. Pura/testável.

    Regras (do mais novo pro mais antigo): DONE = sucesso/progresso → PARA (reseta). FAILED+infra =
    não é tentativa → PULA (não conta, não quebra). FAILED+erro cuja assinatura MUDOU vs a mais
    recente → PARA (progrediu). Pendente (queued/running/verifying) = tentativa despachada → conta,
    mas não fixa assinatura. O resto (failed mesma assinatura, pendente) conta."""
    streak = 0
    sig: str | None = None
    for state, text in reversed(runs):
        if state == "done":
            break  # correct concluído = progresso real → zera o streak
        if state == "failed":
            if _is_infra(text, infra_markers):
                continue  # infra: não é tentativa real → pula (não conta, não quebra)
            this = correct_error_signature(text)
            if sig is not None and this != sig:
                break  # erro MUDOU → o motor progrediu → não é teimosia no mesmo ponto
            sig = this
        streak += 1  # failed-mesma-assinatura OU pendente (despachado) = tentativa
    return streak
