#!/usr/bin/env python3
"""Updater-sidecar (ADR-0002, itens 5-6): executa o SWAP do container roboto.

Roda DENTRO do sidecar efêmero (lançado por ``roboto.app.updater.comando_sidecar`` via docker.sock,
usando a imagem do digest ALVO — que já traz este script novo). **NÃO é unit-testado** porque
orquestra docker real; a lógica de DECISÃO (drenar/lançar) é testada em ``roboto.app.updater``.

Fluxo:
  1. ``docker pull`` do digest ALVO e retag p/ ``<image>:stable`` (a tag que o compose referencia);
  2. ``docker compose -p <project> up -d`` → recria o serviço com a imagem nova (mesma config/volumes);
  3. espera o ``/healthz`` ficar verde (health gate);
  4. se NÃO ficar verde e ``rollback_safe=1``: retag do digest ANTERIOR p/ ``:stable`` + ``up -d``
     de novo (rollback). Se ``rollback_safe=0``, NÃO reverte sozinho — deixa o estado p/ o humano.

PRÉ-REQUISITOS DE DEPLOY (não valido aqui; precisa de validação ao vivo):
  - o sidecar precisa do arquivo compose do projeto no CWD (ou montado);
  - o ``docker.sock`` montado (o ``comando_sidecar`` já faz);
  - o compose deve referenciar a imagem pela tag de canal (``:stable``).

Config via env ``ROBOTO_SWAP_*`` (setadas pelo ``comando_sidecar``).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request


def _run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    return proc.returncode, (proc.stdout + proc.stderr)


def _esta_saudavel(url: str, tentativas: int = 30, intervalo_s: float = 2.0) -> bool:
    """Poll do ``/healthz`` do container recriado; True ao primeiro 200 dentro da janela."""
    for _ in range(tentativas):
        try:
            with urllib.request.urlopen(url, timeout=3) as resposta:  # noqa: S310
                if resposta.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(intervalo_s)
    return False


def _sobe_imagem(repo: str, digest: str, projeto: str) -> tuple[int, str]:
    """Retag do ``repo@digest`` p/ ``repo:stable`` e ``compose up -d`` do projeto."""
    codigo, saida = _run(["docker", "tag", f"{repo}@{digest}", f"{repo}:stable"])
    if codigo != 0:
        return codigo, saida
    return _run(["docker", "compose", "-p", projeto, "up", "-d"])


def main() -> int:
    repo = os.environ.get("ROBOTO_SWAP_IMAGE", "")
    alvo = os.environ.get("ROBOTO_SWAP_TARGET", "")
    anterior = os.environ.get("ROBOTO_SWAP_PREVIOUS", "")
    projeto = os.environ.get("ROBOTO_SWAP_PROJECT", "")
    health = os.environ.get("ROBOTO_SWAP_HEALTH", "http://localhost:8080/healthz")
    rollback_safe = os.environ.get("ROBOTO_SWAP_ROLLBACK_SAFE", "1") == "1"
    if not (repo and alvo and projeto):
        print("updater: faltam ROBOTO_SWAP_IMAGE/TARGET/PROJECT — aborto", file=sys.stderr)
        return 2

    codigo, saida = _run(["docker", "pull", f"{repo}@{alvo}"])
    if codigo != 0:
        print(f"updater: pull do alvo falhou — {saida}", file=sys.stderr)
        return 1

    codigo, saida = _sobe_imagem(repo, alvo, projeto)
    if codigo != 0:
        print(f"updater: up do alvo falhou — {saida}", file=sys.stderr)
        return 1

    if _esta_saudavel(health):
        print(f"updater: swap p/ {alvo} OK (health verde).")
        return 0

    # health gate FALHOU — rollback (se seguro).
    if not rollback_safe or not anterior:
        motivo = "rollback_safe=0" if not rollback_safe else "sem digest anterior"
        print(f"updater: health falhou e NÃO reverto ({motivo}) — escala p/ humano.", file=sys.stderr)
        return 1
    print("updater: health falhou — revertendo p/ o digest anterior.", file=sys.stderr)
    _run(["docker", "pull", f"{repo}@{anterior}"])
    _sobe_imagem(repo, anterior, projeto)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
