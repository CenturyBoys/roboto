from datetime import datetime
from unittest.mock import AsyncMock

from roboto.app.postmortem import FalhaPorAssinatura, agregar_falhas
from roboto.orchestrator.model import DeadLetter


async def test_agrega_falhas():
    store = AsyncMock()
    store.list_dead_letter.return_value = [
        DeadLetter(error="empty diff", created_at=datetime.now()),
        DeadLetter(error="Token limit exceeded", created_at=datetime.now()),
    ]

    resultado = await agregar_falhas(store, "tenant", datetime.now())

    assert len(resultado) == 2
    assert isinstance(resultado[0], FalhaPorAssinatura)
    assert resultado[0].kind == "diff_vazio"
    assert resultado[0].contagem == 1


async def test_agrega_falhas_fora_da_janela():
    store = AsyncMock()
    store.list_dead_letter.return_value = [
        DeadLetter(error="empty diff", created_at=datetime(2023, 1, 1)),
    ]

    resultado = await agregar_falhas(store, "tenant", datetime.now())

    assert len(resultado) == 0


async def test_emite_tarefas_postmortem():
    # Implementar teste com mock de GitHub
    pass
