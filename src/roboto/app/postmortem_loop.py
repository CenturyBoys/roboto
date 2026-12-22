from datetime import datetime, timedelta
from typing import Callable, Awaitable

from roboto.app.postmortem import agregar_falhas, emitir_tarefas_postmortem
from roboto.orchestrator.store import Store
from roboto.issues.port import IssueProvider


async def process_postmortem_loop(
    store: Store,
    gh: IssueProvider,
    repo: str,
    manager_callback: Callable[[], Awaitable[None]],
) -> None:
    """Integração do laço de post-mortem - issue #477."""
    janela = datetime.now() - timedelta(days=7)
    falhas = await agregar_falhas(store, "tenant", janela)
    await emitir_tarefas_postmortem(
        [f for f in falhas if f.contagem >= 3], gh, repo, manager_callback
    )