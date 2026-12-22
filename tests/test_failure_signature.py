from roboto.app.failure_signature import FailureKind, classifica_falha


def test_classifica_falha_diff_vazio():
    assert classifica_falha("empty diff") == FailureKind.DIFF_VAZIO
    assert classifica_falha("No DIFF found") == FailureKind.DIFF_VAZIO
    assert classifica_falha("DIFF está vazio") == FailureKind.DIFF_VAZIO


def test_classifica_falha_cap_tokens():
    assert classifica_falha("Token limit exceeded") == FailureKind.CAP_DE_TOKENS
    assert classifica_falha("Cap de tokens atingido") == FailureKind.CAP_DE_TOKENS


def test_classifica_falha_worktree():
    assert classifica_falha("Colisão no worktree") == FailureKind.WORKTREE_COLISAO
    assert classifica_falha("Erro ao criar worktree") == FailureKind.WORKTREE_COLISAO


def test_classifica_falha_oauth():
    assert classifica_falha("Erro de OAuth") == FailureKind.OAUTH
    assert classifica_falha("Falha na autenticação") == FailureKind.OAUTH


def test_classifica_falha_gate():
    assert classifica_falha("Gate do repo falhou") == FailureKind.GATE_REPO


def test_classifica_falha_lease():
    assert classifica_falha("Lease expirado") == FailureKind.LEASE_EXPIRADO


def test_classifica_falha_desconhecida():
    assert classifica_falha("Erro desconhecido") == FailureKind.DESCONHECIDO
    assert classifica_falha("teste") == FailureKind.DESCONHECIDO
