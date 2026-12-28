"""Updater-sidecar (ADR-0002, itens 5-6): aplica a atualização APROVADA via docker.sock.

Um container não se recria limpo (o processo que orquestra o swap morreria no meio). Então, quando
há ``UPDATE_APPROVED`` e a instância está DRENADA (sem run ativo), o daemon lança um updater-sidecar
EFÊMERO via docker.sock; o sidecar (``scripts/updater.py``) faz: pull por digest → recria o roboto
(mesma config) → health gate → rollback p/ o digest anterior se falhar. Honra ``rollback_safe``.

Este módulo é a DECISÃO (drenar? lançar?), testável com um ``docker`` injetável (como a higiene). O
swap roda no sidecar. Config de deploy ausente → status bloqueado (não lança sidecar quebrado).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime

from roboto.orchestrator.model import RunState
from roboto.orchestrator.store import Store

log = logging.getLogger(__name__)

_TERMINAIS = (RunState.DONE, RunState.FAILED, RunState.ABANDONED)


def comando_sidecar(
    *,
    image_repo: str,
    target_digest: str,
    previous_digest: str,
    container_name: str,
    compose_project: str,
    health_url: str,
    rollback_safe: bool,
) -> list[str]:
    """Argv do ``docker run`` que lança o updater-sidecar EFÊMERO. A imagem do sidecar é o digest
    ALVO (já traz o ``scripts/updater.py`` novo); monta o docker.sock p/ ele orquestrar o swap."""
    return [
        "docker", "run", "--rm", "-d", "--name", f"{container_name}-updater",
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "-e", f"ROBOTO_SWAP_IMAGE={image_repo}",
        "-e", f"ROBOTO_SWAP_TARGET={target_digest}",
        "-e", f"ROBOTO_SWAP_PREVIOUS={previous_digest}",
        "-e", f"ROBOTO_SWAP_CONTAINER={container_name}",
        "-e", f"ROBOTO_SWAP_PROJECT={compose_project}",
        "-e", f"ROBOTO_SWAP_HEALTH={health_url}",
        "-e", f"ROBOTO_SWAP_ROLLBACK_SAFE={'1' if rollback_safe else '0'}",
        f"{image_repo}@{target_digest}",
        "python", "scripts/updater.py",
    ]


async def process_update_apply_tick(
    store: Store,
    *,
    tenant: str,
    now: Callable[[], datetime],
    docker: Callable[[list[str]], tuple[int, str]],
    current_digest: str,
    image_repo: str,
    container_name: str,
    compose_project: str,
    health_url: str,
) -> dict[str, object] | None:
    """Se há ``UPDATE_APPROVED`` e a instância está DRENADA, lança o updater-sidecar e grava o
    status (``UPDATE_STATUS``). Idempotente (não relança se ``swapping``). Sem aprovação → no-op."""
    cfg = await store.get_app_config()
    raw = cfg.get("UPDATE_APPROVED", "")
    if not raw:
        return None
    try:
        aprovada = json.loads(raw)
    except (ValueError, TypeError):
        return None
    status_atual = cfg.get("UPDATE_STATUS", "")
    if '"swapping"' in status_atual:
        return None  # troca já em andamento — não relança o sidecar

    target = str(aprovada.get("image_digest", ""))
    if not target or not container_name or not compose_project:
        # config de deploy faltando (container/projeto) OU aprovação sem digest → não lança sidecar
        # quebrado; registra o bloqueio p/ o cockpit mostrar (sem cap silencioso).
        registro: dict[str, object] = {
            "state": "blocked",
            "reason": "faltam ROBOTO_SWAP_CONTAINER/PROJECT ou image_digest na aprovação",
            "at": now().isoformat(),
        }
        await store.set_app_config({"UPDATE_STATUS": json.dumps(registro)}, now())
        return registro

    # DRAIN: não troca com run ativo — deixa o WIP terminar (re-checa no próximo tick).
    runs = await store.list_runs(tenant, 500)
    ativos = [run for run in runs if run.state not in _TERMINAIS]
    if ativos:
        drain: dict[str, object] = {
            "state": "draining", "active": len(ativos), "at": now().isoformat()
        }
        await store.set_app_config({"UPDATE_STATUS": json.dumps(drain)}, now())
        log.info("update-apply: drenando (%d run(s) ativo(s)) — aguardo", len(ativos))
        return drain

    # drenado → lança o sidecar EFÊMERO que faz o swap + health gate + rollback.
    comando = comando_sidecar(
        image_repo=image_repo, target_digest=target, previous_digest=current_digest,
        container_name=container_name, compose_project=compose_project,
        health_url=health_url, rollback_safe=bool(aprovada.get("rollback_safe", True)),
    )
    codigo, _saida = docker(comando)
    registro = {
        "state": "swapping" if codigo == 0 else "failed",
        "version": aprovada.get("version"),
        "target": target,
        "at": now().isoformat(),
    }
    await store.set_app_config({"UPDATE_STATUS": json.dumps(registro)}, now())
    log.info("update-apply: sidecar lançado (code=%s) p/ v%s", codigo, aprovada.get("version"))
    return registro
