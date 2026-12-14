"""Transporte git via SSH (deploy key) — PARTE 2 do card "Repositórios do fleet" (#455).

Alternativa ao token HTTPS (PART 1): o fleet autentica o git (clone/push) com uma chave SSH
Ed25519 gerada no cockpit (ou colada pelo operador). A pública vira uma **Deploy key** (com acesso
de escrita) no repo — ou uma SSH key na conta — e a PRIVADA é selada em repouso (RNF3) e
materializada num arquivo 0600 no boot.

INVARIANTE: o transporte PADRÃO segue HTTPS/token. Nada aqui é chamado quando
``ROBOTO_GIT_TRANSPORT`` está vazio/``https`` — o clone/push seguem byte-idênticos a hoje.

Módulo PURO/testável: só a geração/serialização da chave + a montagem das strings (URL SSH e
``GIT_SSH_COMMAND``). ``materialize_key`` toca o filesystem (escreve a chave 0600), mas é
determinístico e testável com ``tmp_path``. NUNCA logar a chave privada.
"""

from __future__ import annotations

import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

# comentário anexado à chave pública (identifica a origem; é texto público, não segredo).
_KEY_COMMENT = "roboto-fleet"
# nome do arquivo da chave privada materializada no boot (dentro do dir ~/.ssh do roboto).
_KEY_FILENAME = "id_fleet"


def generate_ed25519() -> tuple[str, str]:
    """Gera um par Ed25519 e devolve ``(private_openssh, public_openssh)``.

    - privada: PEM no formato OpenSSH (``-----BEGIN OPENSSH PRIVATE KEY-----``), sem cifra.
    - pública: linha ``ssh-ed25519 AAAA… roboto-fleet`` (formato authorized_keys / deploy key).

    A privada é SEGREDO (selada em repouso, materializada 0600); a pública é segura de expor."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    public = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    ).decode()
    return private, f"{public} {_KEY_COMMENT}"


def ssh_clone_url(repo: str, *, host: str = "") -> str:
    """URL SSH scp-like p/ clonar/empurrar: ``git@{host|github.com}:{repo}.git``. ``repo`` é
    ``owner/name`` (ou grupo aninhado do GitLab); ``host`` vazio = ``github.com``. Diferente do
    HTTPS, NÃO embute segredo (a auth é pela chave do ``GIT_SSH_COMMAND``) — pode logar."""
    return f"git@{host or 'github.com'}:{repo}.git"


def git_ssh_command(key_path: str, known_hosts: str) -> str:
    """Monta o ``GIT_SSH_COMMAND`` que o git usa p/ clone/push: usa SÓ a nossa chave
    (``IdentitiesOnly=yes`` — não tenta o agent/outras), aceita a host key na 1ª conexão
    (``accept-new``: não trava sem TTY, mas detecta troca de host key depois) e grava-a num
    known_hosts GRAVÁVEL (o HOME do roboto pode ser read-only no container)."""
    return (
        f"ssh -i {key_path} -o IdentitiesOnly=yes "
        f"-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known_hosts}"
    )


def materialize_key(private_key: str, *, dir: str) -> str:
    """Escreve a chave privada em ``<dir>/id_fleet`` com modo 0600 (o ssh RECUSA chave com
    permissão frouxa). Cria o ``dir`` 0700 se faltar. Idempotente (reescreve). Devolve o path.
    NUNCA logar o conteúdo."""
    os.makedirs(dir, mode=0o700, exist_ok=True)
    path = os.path.join(dir, _KEY_FILENAME)
    # a chave OpenSSH precisa terminar com newline p/ o ssh aceitá-la.
    content = private_key if private_key.endswith("\n") else private_key + "\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(path, 0o600)
    return path
