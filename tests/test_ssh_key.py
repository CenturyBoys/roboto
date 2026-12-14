"""Módulo de chave SSH (#455 PART 2) — gera/serializa Ed25519 + URL SSH + GIT_SSH_COMMAND +
materialização 0600. Puro/determinístico (só ``materialize_key`` toca o disco, via tmp_path)."""

from __future__ import annotations

import os
import stat

from cryptography.hazmat.primitives import serialization

from roboto.app.ssh_key import (
    generate_ed25519,
    git_ssh_command,
    materialize_key,
    ssh_clone_url,
)


def test_generate_ed25519_roundtrip() -> None:
    private, public = generate_ed25519()
    # pública = linha authorized_keys/deploy key começando por ssh-ed25519 + comentário do fleet.
    assert public.startswith("ssh-ed25519 ")
    assert public.endswith(" roboto-fleet")
    # privada = OpenSSH PEM sem senha; parseia de volta (round-trip) sem erro.
    assert "-----BEGIN OPENSSH PRIVATE KEY-----" in private
    loaded = serialization.load_ssh_private_key(private.encode(), password=None)
    assert loaded is not None
    # duas gerações dão chaves distintas.
    other_private, _ = generate_ed25519()
    assert other_private != private


def test_ssh_clone_url_forms() -> None:
    # host vazio = github.com; host explícito (GitLab/GHE) sobrescreve. Scp-like, sem token.
    assert ssh_clone_url("acme/app") == "git@github.com:acme/app.git"
    assert ssh_clone_url("acme/app", host="gitlab.com") == "git@gitlab.com:acme/app.git"
    assert ssh_clone_url("grp/sub/proj", host="git.acme.io") == "git@git.acme.io:grp/sub/proj.git"


def test_git_ssh_command_string() -> None:
    cmd = git_ssh_command("/k/id_fleet", "/k/known_hosts")
    assert cmd == (
        "ssh -i /k/id_fleet -o IdentitiesOnly=yes "
        "-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/k/known_hosts"
    )


def test_materialize_key_writes_0600(tmp_path) -> None:  # type: ignore[no-untyped-def]
    private, _ = generate_ed25519()
    ssh_dir = str(tmp_path / ".ssh")
    path = materialize_key(private, dir=ssh_dir)
    assert os.path.isfile(path)
    assert path.endswith("/id_fleet")
    # modo 0600 (o ssh recusa permissão frouxa).
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600
    # conteúdo termina com newline + reparseia (materializou a chave boa).
    with open(path, encoding="utf-8") as fh:
        content = fh.read()
    assert content.endswith("\n")
    assert serialization.load_ssh_private_key(content.encode(), password=None) is not None
    # idempotente: reescrever não quebra.
    assert materialize_key(private, dir=ssh_dir) == path
