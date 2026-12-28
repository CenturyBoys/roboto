"""Cifra opt-in dos SEGREDOS do ``app_config`` (RNF3) — encrypt-at-rest tolerante.

Problema: o ``app_config`` guarda os tokens (GitHub/Telegram/OpenRouter/…) em CLARO no banco.
Solução OPT-IN: se ``ROBOTO_SECRET_KEY`` (chave-mestra Fernet) existir no ambiente, o store CIFRA os
valores das chaves-segredo ao gravar e DECIFRA ao ler. Sem a chave, o comportamento é idêntico ao de
hoje (texto em claro). A chave-mestra vive SÓ no ambiente — nunca no banco que ela protege.

Invariantes (não-negociáveis):
- Sem ``ROBOTO_SECRET_KEY`` → byte-idêntico a hoje (``ConfigCipher.from_env`` devolve ``None``).
- Ligar a chave é NÃO-QUEBRANTE: valores antigos em claro (sem o prefixo ``enc:v1:``) seguem
  legíveis (``unseal`` passa-os adiante inalterados) — tolerância ao legado.
- ``seal`` é idempotente: valor já cifrado (com o prefixo) não é cifrado de novo.
- NUNCA logar valores (nem claro nem cifrado) nem persistir a chave-mestra.
"""

from __future__ import annotations

from collections.abc import Mapping

from cryptography.fernet import Fernet, InvalidToken

# Chaves do ``app_config`` cujos VALORES são segredos (tokens/keys). Só estas são cifradas; status
# maps, ids de coluna e flags são configuração não-sensível e passam em claro. Cruzado com
# ``SETTABLE_KEYS`` (roboto.config): incluímos tudo que parece token/segredo.
SECRET_KEYS: frozenset[str] = frozenset(
    {
        "GITHUB_API_TOKEN",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_WEBHOOK_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "OPENROUTER_API_KEY",
        "STT_API_KEY",
        "TAVILY_API_KEY",
        "JIRA_API_TOKEN",
        "MONDAY_API_TOKEN",
        "TRELLO_KEY",
        "TRELLO_TOKEN",
        "GITLAB_TOKEN",  # PAT/project/OAuth do code forge GitLab (Trilha Q) — GITLAB_HOST não é
        "GITLAB_WEBHOOK_TOKEN",  # segredo do X-Gitlab-Token do webhook GitLab (Trilha Q)
        "ROBOTO_SSH_PRIVATE_KEY",  # chave SSH privada do fleet (#455) — a PÚBLICA não é segredo
        "PROVIDER_ACCOUNTS",  # JSON com credenciais das contas extra de provedor (multi-provedor)
        "VSCODE_PASSWORD",  # senha do code-server (VS Code web) — configurável pelo cockpit
    }
)

# Marca de valor CIFRADO. Versionado p/ permitir evolução futura do esquema sem ambiguidade.
_PREFIX = "enc:v1:"


class ConfigCipher:
    """Cifra/decifra os valores-segredo do ``app_config`` com Fernet (AES-128-CBC + HMAC).

    A chave é uma Fernet key (base64-urlsafe de 32 bytes) — gere com ``Fernet.generate_key()``.
    """

    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode())
        except (ValueError, TypeError) as exc:
            # NÃO incluímos a chave na mensagem (nunca logar segredo).
            raise ValueError(
                "ROBOTO_SECRET_KEY inválida: não é uma chave Fernet "
                "(gere com Fernet.generate_key())"
            ) from exc

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ConfigCipher | None:
        """``None`` se ``ROBOTO_SECRET_KEY`` ausente/vazia (cifra desligada = comportamento de
        hoje); senão constrói o cipher (falha-rápido se a chave for malformada)."""
        key = env.get("ROBOTO_SECRET_KEY", "")
        if not key:
            return None
        return cls(key)

    def seal(self, values: Mapping[str, str]) -> dict[str, str]:
        """Cifra os valores das chaves-segredo não-vazias e ainda não cifradas. Chaves não-segredo e
        valores já cifrados (com o prefixo) passam inalterados. Idempotente."""
        out = dict(values)
        for key in SECRET_KEYS:
            value = out.get(key)
            if not value or value.startswith(_PREFIX):
                continue
            token = self._fernet.encrypt(value.encode()).decode()
            out[key] = _PREFIX + token
        return out

    def unseal(self, values: Mapping[str, str]) -> dict[str, str]:
        """Decifra todo valor cifrado (com o prefixo ``enc:v1:``). Valores SEM o prefixo passam
        inalterados — tolerância ao legado em claro (não-quebrante). Falha de decifra (chave errada
        ou dado corrompido) → ``ValueError`` claro (sem expor cifra/claro na mensagem)."""
        out = dict(values)
        for key, value in values.items():
            if not value.startswith(_PREFIX):
                continue
            token = value[len(_PREFIX) :].encode()
            try:
                out[key] = self._fernet.decrypt(token).decode()
            except InvalidToken as exc:
                raise ValueError(
                    f"falha ao decifrar {key} do app_config: "
                    "ROBOTO_SECRET_KEY errada ou valor corrompido"
                ) from exc
        return out
