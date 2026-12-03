"""Gate de verificabilidade (Verifier's Law): classifica código/esforço/humano e roteia."""

from __future__ import annotations

from roboto.app.verify_gate import (
    VerifyTier,
    classify,
    evaluate,
    extract_criteria,
    needs_human_body,
)


def test_extract_criteria_da_secao() -> None:
    body = (
        "## Contexto\nblah\n## Critérios de aceite\n"
        "- [ ] Implementar o parser de QR\n"
        "- [x] Testar em iPhone real\n"
        "## DoD\n- [ ] não conta (outra seção)\n"
    )
    crit = extract_criteria(body)
    assert crit == ["Implementar o parser de QR", "Testar em iPhone real"]
    assert extract_criteria("## Contexto\nsem critérios") == []


def test_classify_humano_device_fisico() -> None:
    assert classify("Testar leitura de QR em aparelhos Android e iOS reais") is VerifyTier.HUMANO
    assert classify("Validar manualmente o fluxo no dispositivo real") is VerifyTier.HUMANO
    assert classify("Definir o fluxo do lojista no PDV") is VerifyTier.HUMANO  # decisão de produto
    assert classify("Aprovação do cliente sobre a estética") is VerifyTier.HUMANO


def test_classify_esforco_browser() -> None:
    # reproduzível construindo o verificador (browser headless / e2e)
    assert classify("Reproduzir o header Permissions-Policy no navegador") is VerifyTier.ESFORCO
    assert classify("Teste e2e com Playwright da página de resgate") is VerifyTier.ESFORCO
    assert classify("Conferir o header CSP na resposta") is VerifyTier.ESFORCO


def test_classify_codigo_default() -> None:
    assert classify("Implementar o avanço de fase com teste unitário") is VerifyTier.CODIGO
    assert classify("Corrigir o bug no cálculo do quórum") is VerifyTier.CODIGO
    assert classify("") is VerifyTier.CODIGO


def test_evaluate_agrupa_e_decide() -> None:
    v = evaluate([
        "Implementar o parser de QR",  # codigo
        "Reproduzir o header no browser",  # esforco
        "Testar em iPhone real",  # humano
    ])
    assert v.codigo and v.esforco and v.humano
    assert v.dispatch is True  # há verificável → segue
    assert v.needs_human is True  # há humano → issue à parte
    assert v.tudo_humano is False  # não é 100% humano


def test_evaluate_tudo_humano_nao_despacha() -> None:
    v = evaluate([
        "Testar QR em aparelhos Android e iOS físicos",
        "Homologar com o lojista no balcão",
    ])
    assert v.dispatch is False and v.tudo_humano is True and v.needs_human is True


def test_needs_human_body_linka_origem() -> None:
    body = needs_human_body(431, ["Testar em device real", "Decidir fluxo do lojista"])
    assert "#431" in body and "Parte da #431" in body
    assert "Testar em device real" in body and "precisa de **você**" in body
