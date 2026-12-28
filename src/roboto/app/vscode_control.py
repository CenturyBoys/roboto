"""Controle do VS Code web (``code-server``): Ligar / Abrir / Desligar pelo cockpit (#455).

CONTEXTO: um container ``code-server`` (VS Code no navegador) edita o volume ``/work`` do MOTOR — os
MESMOS arquivos que o motor vê (mesma ideia do GitHub Codespaces). Ele já vive no docker-compose; o
operador quer ligá-lo/abri-lo/desligá-lo SEM terminal. O container ``app`` TEM o ``docker`` CLI + o
socket do host (ele já sobe containers irmãos em ``service_provision``), então o daemon gerencia o
container do code-server.

Determinismo-primeiro: os args do docker são FIXOS (nada de input do modelo/usuário interpolado além
da config lida uma vez do ambiente). Tudo via um ``docker`` INJETÁVEL (``(args)->(rc,out)``) →
testável sem docker real. Degrada (nunca crasha) se não há docker, igual a ``service_provision``.

IMPORTANTE: a senha (``VSCODE_PASSWORD``) NUNCA é logada nem devolvida — só vai nos args do
``docker run`` (``-e PASSWORD=…``), que não são ecoados em nenhum Result.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

Docker = Callable[[list[str]], tuple[int, str]]

# config lida UMA vez do ambiente (defaults = o que está no docker-compose). A senha é lida só na
# hora do `start` (nunca guardada num módulo-global longevo nem ecoada).
_CONTAINER = os.environ.get("ROBOTO_VSCODE_CONTAINER", "continuous_development-vscode-1")
_URL = os.environ.get("ROBOTO_VSCODE_URL", "http://localhost:8089")
_WORK_VOLUME = os.environ.get("ROBOTO_WORK_VOLUME", "continuous_development_work")
_IMAGE = "codercom/code-server:latest"
_PORT_MAP = "8089:8080"


def _docker(args: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(  # noqa: S603,S607 — args fixos do harness, não input do modelo
            ["docker", *args], capture_output=True, text=True, timeout=120,
        )
    except FileNotFoundError:
        # SEM docker no container → degrada em vez de crashar (igual a service_provision). As rotas
        # transformam esse rc em um Err legível; o cockpit mostra o motivo.
        return 127, "docker não encontrado no container (controle do VS Code indisponível)"
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _exists(run: Docker) -> bool:
    """O container do code-server EXISTE (parado ou rodando)? Via ``docker inspect`` (rc==0)."""
    rc, _ = run(["inspect", _CONTAINER])
    return rc == 0


def status(docker: Docker | None = None) -> dict[str, object]:
    """``docker inspect -f '{{.State.Running}}' <name>`` → running true/false (false se o container
    não existe / inspect rc!=0). Sempre devolve a ``url`` (fixa da config)."""
    run = docker or _docker
    rc, out = run(["inspect", "-f", "{{.State.Running}}", _CONTAINER])
    running = rc == 0 and out.strip().lower().startswith("true")
    return {"running": running, "url": _URL}


def _run_fresh(run: Docker) -> tuple[int, str]:
    """``docker run`` de um container NOVO com os args fixos (nome/porta/volume/imagem + senha via
    ``-e PASSWORD``). A senha é lida na hora do ``os.environ`` (nunca guardada/ecoada) — só vai no
    arg ``-e PASSWORD`` do docker run, que não é ecoado em nenhum Result."""
    password = os.environ.get("VSCODE_PASSWORD", "dev-vscode-change-me")
    return run([
        "run", "-d", "--name", _CONTAINER,
        "-p", _PORT_MAP,
        "-v", f"{_WORK_VOLUME}:/work",
        "-e", f"PASSWORD={password}",
        "--restart", "unless-stopped",
        _IMAGE,
        "--bind-addr", "0.0.0.0:8080",
        "--disable-telemetry", "--disable-update-check", "/work",
    ])


def start(docker: Docker | None = None) -> Result[dict[str, object], Error]:
    """Liga o code-server. Se o container EXISTE → ``docker start``; se NÃO existe → ``docker run``
    com os args fixos. Devolve Ok com o status novo; docker rc!=0 → Err com a saída (trimada) do
    docker. A senha NUNCA entra no Err."""
    run = docker or _docker
    if _exists(run):
        rc, out = run(["start", _CONTAINER])
    else:
        rc, out = _run_fresh(run)
    if rc != 0:
        return Err(Error("effect", out.strip() or "falha ao ligar o VS Code web"))
    return Ok(status(run))


def recreate(docker: Docker | None = None) -> Result[dict[str, object], Error]:
    """RECRIA o container do zero (stop + rm + run NOVO). Necessário quando a senha muda: ela é
    backeada no ``-e PASSWORD`` na CRIAÇÃO, então ``docker start`` manteria a antiga. Remove o
    container existente (ignora erro se não existe) e sobe fresco com a senha atual do ambiente."""
    run = docker or _docker
    if _exists(run):
        run(["rm", "-f", _CONTAINER])  # para + remove; ignora rc (pode não existir / já parado)
    rc, out = _run_fresh(run)
    if rc != 0:
        return Err(Error("effect", out.strip() or "falha ao recriar o VS Code web"))
    return Ok(status(run))


def stop(docker: Docker | None = None) -> Result[dict[str, object], Error]:
    """Desliga o code-server via ``docker stop <name>``. Ok com o status novo; rc!=0 → Err."""
    run = docker or _docker
    rc, out = run(["stop", _CONTAINER])
    if rc != 0:
        return Err(Error("effect", out.strip() or "falha ao desligar o VS Code web"))
    return Ok(status(run))
