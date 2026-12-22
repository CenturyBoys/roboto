"""Breakdown de épico (refino): detecção determinística + parse de sub-issues esqueleto."""

from __future__ import annotations

from roboto.agents.breakdown import (
    Breakdown,
    DecomposeVerdict,
    SubIssueSkeleton,
    breakdown_verdict,
    fold_dod_phases,
    fold_research_pairs,
    is_architectural,
    is_decomposable,
    is_epic,
    needs_ux,
    normalize_dependencies,
    parse_breakdown,
    review_breakdown,
    skeleton_body,
    strip_ceremony,
)
from roboto.app.deps import blocked_by

# --- detecção de épico ---


def test_epic_word_in_title_is_epic() -> None:
    assert is_epic("Épico: Rate limiting transversal", "") is True
    assert is_epic("[EPIC] gamificação", "") is True


def test_normal_issue_is_not_epic() -> None:
    assert is_epic("feat: adicionar botão de logout", "## Contexto\numa coisa só") is False


def test_epic_by_body_signals() -> None:
    # palavra "épico" no corpo + muitos checkboxes = ≥2 sinais
    body = "Este épico cobre várias frentes.\n" + "\n".join(f"- [ ] item {i}" for i in range(9))
    assert is_epic("feat: proteção transversal", body) is True


def test_one_signal_not_enough() -> None:
    # só muitos checkboxes, sem outros sinais → não é épico (evita falso-positivo)
    body = "\n".join(f"- [ ] item {i}" for i in range(9))
    assert is_epic("feat: checklist grande", body) is False


def test_epicentro_nao_dispara() -> None:
    # "épico" é palavra; "epicentro" não deve casar
    assert is_epic("fix: corrigir epicentro do bug", "nada aqui") is False


def test_filha_de_epico_nao_eh_epico() -> None:
    # esqueleto de sub-issue: cita "Parte do épico #N" + "Esqueleto do breakdown" → dispararia
    # épico-word + breakdown-hint (2 sinais), mas é FILHA, não épico (sem duplo nível).
    body = (
        "## Pontos a cobrir\n- Implementar o quórum 80%\n\nDepende de #286\n\n"
        "> Esqueleto do breakdown — refinar a fundo (DoR).\n\nParte do épico #73."
    )
    assert is_epic("Implementar o quórum 80% e redução de chave", body) is False


# --- parse do breakdown ---


def test_parse_items_and_points() -> None:
    text = (
        "ITEM: ADR + regra no AGENTS.md\n"
        "- escrever ADR\n"
        "- citar no AGENTS.md\n"
        "ITEM: logger com redaction\n"
        "- mascarar email/telefone\n"
    )
    bd = parse_breakdown(text)
    assert [i.title for i in bd.items] == ["ADR + regra no AGENTS.md", "logger com redaction"]
    assert bd.items[0].points == ["escrever ADR", "citar no AGENTS.md"]
    # encadeamento: 1º independente, 2º depende do anterior
    assert bd.items[0].depends_on_prev is False
    assert bd.items[1].depends_on_prev is True


def test_depende_nenhuma_quebra_a_cadeia() -> None:
    text = "ITEM: A\n- x\nITEM: B\nDEPENDE: nenhuma\n- y\n"
    bd = parse_breakdown(text)
    assert bd.items[1].depends_on_prev is False  # marcado independente


def test_parse_ignora_ruido_antes_do_primeiro_item() -> None:
    bd = parse_breakdown("blá blá conversa\n- ponto solto\nITEM: real\n- p1\n")
    assert len(bd.items) == 1
    assert bd.items[0].title == "real"


def test_parse_vazio() -> None:
    assert parse_breakdown("").items == []


# --- corpo do esqueleto casa com o gate de dependência ---


def test_skeleton_body_encadeia_no_gate() -> None:
    item = SubIssueSkeleton(title="logger", points=["mascarar email"], depends_on_prev=True)
    body = skeleton_body(item, dep_number=42)
    assert "mascarar email" in body
    # a frase "Depende de #42" tem que ser detectada pelo gate blocked_by (app/deps.py)
    assert blocked_by(body) == [42]


def test_skeleton_body_primeiro_item_sem_dependencia() -> None:
    item = SubIssueSkeleton(title="ADR", points=[], depends_on_prev=False)
    body = skeleton_body(item, dep_number=None)
    assert blocked_by(body) == []
    assert "(a detalhar)" in body  # sem pontos → placeholder


def test_skeleton_body_sempre_semeia_dod_readiness() -> None:
    # toda sub-issue nasce com o bloco de DoD (prontidão estrutural → mais merge).
    body = skeleton_body(SubIssueSkeleton("Implementar X", ["codar"], False), dep_number=None)
    assert "Definition of Done" in body
    assert "Resultado esperado" in body
    assert "Exige teste?" in body
    assert "Conformidade" in body  # casa com a escada de severidade do review


def test_skeleton_body_semeia_pesquisa_em_decisao() -> None:
    # sub-issue de DECISÃO (convenção) → semeia o bloco 🔎 + queries-semente dos pontos de pesquisa
    item = SubIssueSkeleton(
        title="Definir convenção de versão",
        points=["Pesquisar melhores práticas de versionamento", "Escolher entre prefixo e header"],
        depends_on_prev=False,
    )
    body = skeleton_body(item, dep_number=None)
    assert "🔎 Pesquisa" in body
    assert "1. melhores práticas de versionamento" in body  # tirou o verbo "Pesquisar"
    assert "2. prefixo e header" in body  # tirou "Escolher entre"


def test_skeleton_body_sem_pesquisa_em_tarefa_comum() -> None:
    # pesquisa NÃO é obrigatória: tarefa de implementação não ganha o bloco 🔎
    item = SubIssueSkeleton(
        title="Implementar endpoint de versão",
        points=["Criar rota /version", "Retornar JSON"],
        depends_on_prev=True,
    )
    body = skeleton_body(item, dep_number=10)
    assert "🔎" not in body


# --- dependência NOMEADA (DAG) no parser ---


def test_parse_dependencia_nomeada_forma_dag() -> None:
    text = (
        "ITEM: pesquisa\n- levantar\n"
        "ITEM: adr\n- decidir\nDEPENDE: #1\n"
        "ITEM: schema\n- campos\nDEPENDE: #2\n"
        "ITEM: scheduler\n- worker\nDEPENDE: #3\n"
        "ITEM: quorum\n- regra\nDEPENDE: #3\n"  # pendura no schema, NÃO no scheduler
    )
    bd = parse_breakdown(text)
    assert [it.depends_on_index for it in bd.items] == [None, 0, 1, 2, 2]
    # quórum (idx 4) depende do schema (idx 2), não do item imediatamente anterior
    assert bd.items[4].depends_on_index == 2
    assert bd.items[4].depends_on_prev is False


def test_parse_dependencia_nomeada_invalida_cai_no_default() -> None:
    # "#9" não aponta p/ item anterior válido → ignora e encadeia no anterior (default conservador)
    bd = parse_breakdown("ITEM: a\n- x\nITEM: b\n- y\nDEPENDE: #9\n")
    assert bd.items[1].depends_on_index is None
    assert bd.items[1].depends_on_prev is True


# --- detectores de dimensão ---


def test_is_architectural_detecta_decisao() -> None:
    assert is_architectural("Épico: scheduler durável", "worker idempotente, exactly-once") is True
    assert is_architectural("Precisa de ADR", "duas visões → decisão") is True
    assert is_architectural("Ajustar copy do botão", "trocar texto") is False


def test_needs_ux_detecta_usuario_final() -> None:
    assert needs_ux("Fluxo do jogador", "recebe notificação na tela e vê ranking") is True
    assert needs_ux("Migração de índice no banco", "adicionar coluna") is False


# --- gate determinístico de cobertura (review_breakdown) ---


def _bd(*titles: str) -> Breakdown:
    return Breakdown(items=[SubIssueSkeleton(t, [], i > 0) for i, t in enumerate(titles)])


def test_review_avisa_arquitetural_sem_pesquisa_e_adr() -> None:
    body = "scheduler durável com jobs idempotentes e exactly-once"
    bd = _bd("Implementar scheduler", "Implementar regras")
    warns = review_breakdown("Épico: torneios", body, bd)
    assert any("PESQUISA" in w for w in warns)
    assert any("ADR" in w for w in warns)


def test_review_ok_quando_arquitetural_tem_pesquisa_e_adr() -> None:
    body = "scheduler durável idempotente"
    bd = _bd("Pesquisa de boas práticas", "Arquitetura — duas visões → ADR", "Implementar worker")
    warns = review_breakdown("Épico: torneios", body, bd)
    assert not any("PESQUISA" in w or "ADR" in w for w in warns)


def test_review_avisa_usuario_final_sem_ui() -> None:
    body = "jogador recebe notificação e vê o ranking na tela"
    bd = _bd("Implementar scheduler", "Implementar quórum")
    warns = review_breakdown("Épico: torneio", body, bd)
    assert any("UI/JORNADA" in w for w in warns)


def test_review_avisa_doc_no_ultimo_item() -> None:
    bd = _bd("Implementar", "Documentar fluxo e regras")
    warns = review_breakdown("Épico X", "coisa simples", bd)
    assert any("ÚLTIMO" in w for w in warns)


def test_review_avisa_item_inchado() -> None:
    bd = _bd("Implementar prazos, extensão, finalização, ranking e prêmio")
    warns = review_breakdown("Épico X", "simples", bd)
    assert any("INCHADA" in w for w in warns)


# --- seeding por dimensão no corpo do esqueleto ---


def test_skeleton_body_semeia_ux_em_item_de_jornada() -> None:
    item = SubIssueSkeleton("UI da jornada do torneio", ["telas de inscrição e resultado"], False)
    body = skeleton_body(item, dep_number=None)
    assert "🎭 Jornada & UI" in body


def test_skeleton_body_semeia_migracao_em_item_de_schema() -> None:
    item = SubIssueSkeleton("Modelo de dados do torneio", ["adicionar campo scheduledAt"], False)
    body = skeleton_body(item, dep_number=None)
    assert "🗄️ Migração" in body
    assert "Backfill" in body


def test_skeleton_body_semeia_garantias_em_item_duravel() -> None:
    item = SubIssueSkeleton("Implementar scheduler/worker durável", ["job idempotente"], False)
    body = skeleton_body(item, dep_number=None)
    assert "🔒 Garantias transversais" in body


# --- T1: gate de decomponibilidade (átomo × épico) ---


async def test_spike_de_pesquisa_nao_e_decomponivel() -> None:
    # o caso #486: spike de discovery de artefato único (título "Pesquisar ...") é ÁTOMO, mesmo com
    # "épico" e muitos checkboxes no corpo. Determinístico (is_single_deliverable), sem decider.
    body = "Este estudo alimenta o épico #477.\n" + "\n".join(f"- [ ] crit {i}" for i in range(10))
    v = await is_decomposable("Pesquisar e validar precedente de contrato", body)
    assert v.decomposable is False
    assert v.source == "heuristica"  # não chamou o Jev


async def test_epico_multi_entregavel_e_decomponivel() -> None:
    # feature real multi-entregável (sem cara de spike/análise): deixa destrinchar (default).
    body = "- Implementar o scheduler\n- Criar a tela de ranking\n- Adicionar a migração de schema"
    v = await is_decomposable("Sistema de torneios com ranking", body)
    assert v.decomposable is True


# --- T2: filtro de issues-cerimônia ---


def test_strip_ceremony_remove_passos_de_dod() -> None:
    bd = Breakdown(items=[
        SubIssueSkeleton("Pesquisar o envelope", ["x"], False),
        SubIssueSkeleton("Pesquisar o payload", ["y"], True),
        SubIssueSkeleton("Consolidar e revisar o registro", ["z"], True),
        SubIssueSkeleton("Converter perguntas em issues filhas", ["w"], True),
        SubIssueSkeleton("Fechar a issue", ["k"], True),
    ])
    clean, removed = strip_ceremony(bd)
    assert [it.title for it in clean.items] == ["Pesquisar o envelope", "Pesquisar o payload"]
    assert len(removed) == 3  # consolidar, converter, fechar


def test_strip_ceremony_remapeia_dependencia_de_item_removido() -> None:
    # B depende de A (anterior); removemos o item-cerimônia do MEIO → B precisa continuar em A.
    bd = Breakdown(items=[
        SubIssueSkeleton("A pesquisa", ["x"], False),
        SubIssueSkeleton("Consolidar o registro", ["c"], True),  # cerimônia no meio
        SubIssueSkeleton("B implementação", ["y"], False, depends_on_index=0),  # depende de A
    ])
    clean, removed = strip_ceremony(bd)
    assert [it.title for it in clean.items] == ["A pesquisa", "B implementação"]
    assert clean.items[1].depends_on_index == 0  # re-mapeado: ainda aponta p/ A (novo índice 0)


def test_strip_ceremony_sem_cerimonia_nao_mexe() -> None:
    bd = Breakdown(items=[SubIssueSkeleton("Implementar X", ["x"], False)])
    clean, removed = strip_ceremony(bd)
    assert clean is bd and removed == []


# --- T3: fan-in × cadeia espúria ---


def test_normalize_colapsa_cadeia_de_pesquisa_em_fanin() -> None:
    # 5 frentes de pesquisa serializadas + consolidador → fan-in: frentes paralelas, agregador em
    # todas (o shape do breakdown ruim do #486: 498→…→503).
    bd = parse_breakdown(
        "ITEM: Pesquisar envelope\n- a\n"
        "ITEM: Pesquisar payload\n- b\n"
        "ITEM: Pesquisar garantias\n- c\n"
        "ITEM: Pesquisar testes\n- d\n"
        "ITEM: Consolidar o registro\n- e\n"
    )
    assert [it.depends_on_prev for it in bd.items[1:]] == [True, True, True, True]  # era cadeia
    norm = normalize_dependencies(bd)
    assert [it.depends_on_indices for it in norm.items[:4]] == [(), (), (), ()]  # frentes soltas
    assert norm.items[4].depends_on_indices == (0, 1, 2, 3)  # agregador depende de TODAS


def test_fold_research_pairs_dobra_pesquisar_na_implementar() -> None:
    # micro-decomposição (#372): "Pesquisar X" + "Implementar X" → a pesquisa some, seus pontos vão
    # pra impl (viram 🔎), e a dep da impl na pesquisa cai (vira independente).
    bd = parse_breakdown(
        "ITEM: Pesquisar detecção de versão\n- decidir onupdatefound vs polling\n"
        "ITEM: Implementar detecção de versão\n- sw.js\nDEPENDE: #1\n"
    )
    folded, titles = fold_research_pairs(bd)
    assert [it.title for it in folded.items] == ["Implementar detecção de versão"]
    assert titles == ["Pesquisar detecção de versão"]
    # ponto da pesquisa foi dobrado na impl + a impl ficou independente (não depende de item sumido)
    assert "decidir onupdatefound vs polling" in folded.items[0].points
    assert folded.items[0].depends_on_index is None and not folded.items[0].depends_on_indices


def test_fold_research_pairs_shape_do_80() -> None:
    # 4 pares pesquisa+impl + doc + teste → 4 impl + doc + teste (sai de 10 p/ 6)
    raw = ""
    for x in ("detecção", "version-gating", "cache", "observabilidade"):
        raw += f"ITEM: Pesquisar {x}\n- estudar\n"
        raw += f"ITEM: Implementar {x}\n- codar\nDEPENDE: da anterior\n"
    raw += "ITEM: Documentar fluxo (ADR)\n- adr\nITEM: Testar fluxo\n- e2e\n"
    folded, titles = fold_research_pairs(parse_breakdown(raw))
    sobrou = [it.title for it in folded.items]
    assert len(sobrou) == 6
    assert not any(t.startswith("Pesquisar") for t in sobrou)  # nenhuma pesquisa sobrou
    assert len(titles) == 4


def test_fold_research_pairs_preserva_pesquisa_sem_impl_par() -> None:
    # discovery/ADR TRANSVERSAL avulso (sem "Implementar <mesmo assunto>") NÃO é dobrado
    bd = parse_breakdown(
        "ITEM: Pesquisar precedente de contrato\n- levantar\nITEM: Implementar cupom\n- x\n"
    )
    folded, titles = fold_research_pairs(bd)
    assert titles == []  # assuntos diferentes → nada a dobrar
    assert len(folded.items) == 2


# --- fold_dod_phases: contrato/validação/teste/doc = DoD interno da fatia vertical ---


def test_fold_dod_dobra_validacao_e_doc_na_impl() -> None:
    # fatia vertical: impl + validação + doc → 1 entrega com validação/doc como DoD interno.
    bd = parse_breakdown(
        "ITEM: Implementar consulta de auditoria\n- endpoint\n"
        "ITEM: Implementar validação funcional\n- cobrir casos\nDEPENDE: #1\n"
        "ITEM: Registrar decisões e atualizar documentação\n- adr\nDEPENDE: #2\n"
    )
    folded, titles = fold_dod_phases(bd)
    assert [it.title for it in folded.items] == ["Implementar consulta de auditoria"]
    assert len(titles) == 2  # validação + doc absorvidas
    pts = folded.items[0].points
    assert any("(DoD)" in p for p in pts)  # fase virou checkbox de DoD
    assert "cobrir casos" in pts and "adr" in pts


def test_fold_dod_guard_fundacao_compartilhada() -> None:
    # contrato do qual VÁRIOS dependem = fundação compartilhada → NÃO dobra (fica issue própria).
    bd = parse_breakdown(
        "ITEM: Definir contrato dos eventos\n- schema\n"
        "ITEM: Implementar consulta\n- q\nDEPENDE: #1\n"
        "ITEM: Implementar jornada e UI\n- ui\nDEPENDE: #1\n"
    )
    folded, titles = fold_dod_phases(bd)
    assert titles == []  # contrato é hub (2 dependentes) → preservado
    assert len(folded.items) == 3


def test_fold_dod_cadeia_de_resgate_508_513() -> None:
    # o shape real: contrato(hub) + auditar + consulta + UI + validação + doc. Validação e doc
    # (tail, 1 dependente cada) dobram na entrega; contrato-hub e entregas ficam. 6 → 4.
    bd = parse_breakdown(
        "ITEM: Definir contrato dos eventos de resgate\n- schema\n"
        "ITEM: Auditar o resgate digital existente\n- mapear\nDEPENDE: #1\n"
        "ITEM: Implementar consulta de auditoria\n- query\nDEPENDE: #1\n"
        "ITEM: Implementar jornada e UI de resgate\n- tela\nDEPENDE: #1\n"
        "ITEM: Implementar validação funcional\n- testes\nDEPENDE: #3\n"
        "ITEM: Registrar decisões e atualizar documentação\n- doc\nDEPENDE: #1\n"
    )
    folded, titles = fold_dod_phases(bd)
    sobrou = [it.title for it in folded.items]
    assert len(sobrou) == 4  # saiu de 6
    assert "Implementar validação funcional" not in sobrou
    assert "Registrar decisões e atualizar documentação" not in sobrou
    assert "Definir contrato dos eventos de resgate" in sobrou  # hub preservado


def test_fold_dod_tudo_fase_nao_esvazia() -> None:
    # se NÃO há entrega (tudo DoD), não dobra nada (não esvazia o breakdown).
    bd = parse_breakdown(
        "ITEM: Definir contrato\n- a\nITEM: Documentar fluxo\n- b\nDEPENDE: #1\n"
    )
    folded, titles = fold_dod_phases(bd)
    assert titles == [] and len(folded.items) == 2


def test_fold_dod_sem_fase_nao_mexe() -> None:
    bd = parse_breakdown("ITEM: Implementar X\n- x\nITEM: Implementar Y\n- y\n")
    folded, titles = fold_dod_phases(bd)
    assert titles == [] and folded is bd


def test_run_breakdown_pipeline_ponto_unico() -> None:
    # a pipeline unificada aplica cerimônia + pesquisa→impl + DoD→entrega + fan-in de uma vez.
    from roboto.agents.breakdown import run_breakdown_pipeline
    bd = parse_breakdown(
        "ITEM: Pesquisar consulta de auditoria\n- estudar\n"
        "ITEM: Implementar consulta de auditoria\n- endpoint\nDEPENDE: #1\n"
        "ITEM: Implementar validação funcional\n- testes\nDEPENDE: #2\n"
        "ITEM: Registrar decisões e atualizar documentação\n- adr\nDEPENDE: #3\n"
        "ITEM: Fechar a issue\n- done\nDEPENDE: #4\n"
    )
    r = run_breakdown_pipeline(bd)
    titulos = [it.title for it in r.breakdown.items]
    assert titulos == ["Implementar consulta de auditoria"]  # 5 → 1 entrega
    assert r.removed_ceremony  # "Fechar a issue"
    assert r.folded_research == ["Pesquisar consulta de auditoria"]  # mesmo assunto → dobra
    assert len(r.folded_dod) == 2  # validação + doc


def test_normalize_nao_toca_cadeia_de_implementacao() -> None:
    # sequência REAL (implementar): B pode precisar de A — NÃO colapsa.
    bd = parse_breakdown(
        "ITEM: Implementar schema\n- a\nITEM: Implementar worker\n- b\nITEM: Implementar UI\n- c\n"
    )
    norm = normalize_dependencies(bd)
    assert norm is bd  # inalterado


# --- fan-in end-to-end: parser → corpo com múltiplos #N ---


def test_parse_fanin_nomeado() -> None:
    bd = parse_breakdown(
        "ITEM: a\n- x\nITEM: b\n- y\nITEM: consolida\n- z\nDEPENDE: #1, #2\n"
    )
    assert bd.items[2].depends_on_indices == (0, 1)
    assert bd.items[2].depends_on_prev is False


def test_skeleton_body_fanin_lista_multiplos_depende() -> None:
    item = SubIssueSkeleton("consolidar", ["z"], False, 0, (0, 1))
    body = skeleton_body(item, None, dep_numbers=(100, 101))
    assert blocked_by(body) == [100, 101]  # o gate vê AMBAS as bloqueadoras


# --- T5: veredito estruturado ---


def test_verdict_block_em_atomo() -> None:
    atom = DecomposeVerdict(False, "entregável único", "heuristica")
    v = breakdown_verdict(
        atom=atom, items_left=9, removed_ceremony=[], normalized=False, warnings=[]
    )
    assert v.status == "block"


def test_verdict_block_quando_so_cerimonia() -> None:
    v = breakdown_verdict(atom=None, items_left=0, removed_ceremony=["Fechar a issue"],
                          normalized=False, warnings=[])
    assert v.status == "block"


def test_verdict_warn_concatena_sinais() -> None:
    v = breakdown_verdict(atom=DecomposeVerdict(True, "ok", "jev"), items_left=3,
                          removed_ceremony=["Consolidar"], normalized=True, warnings=["gap X"])
    assert v.status == "warn"
    assert len(v.reasons) == 3  # cerimônia + fan-in + warning, concatenados


def test_verdict_ok_sem_ressalvas() -> None:
    v = breakdown_verdict(atom=DecomposeVerdict(True, "ok", "heuristica"), items_left=3,
                          removed_ceremony=[], normalized=False, warnings=[])
    assert v.status == "ok"
