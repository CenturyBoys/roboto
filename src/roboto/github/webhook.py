"""Ingest de webhook do GitHub App (inbound): valida assinatura -> normaliza -> ingest.

Lógica pura (sem servidor HTTP): o transporte ASGI é glue fino e entra depois. `tenant` vem do
servidor (qual app/instância recebeu), nunca do payload (D21). Assinatura HMAC-SHA256 obrigatória
(entrega é at-least-once → a idempotência do orquestrador cuida de duplicatas).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from roboto.orchestrator.core import ingest
from roboto.orchestrator.model import Error, GithubEvent, Run
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

# evento GitHub -> (ação relevante -> agente). Evento/ação fora disso é ignorado (202).
_PR_ACTIONS = {"opened": "review", "synchronize": "review", "reopened": "review"}

# Anti-loop (Trilha B): ação do bot NÃO pode re-disparar o bot. Eventos cujo `sender` é o próprio
# bot são ignorados — EXCETO os que alimentam o loop DESEJADO (bot empurra correção -> re-review),
# distinguidos por (event_type, action), não por um filtro-por-actor cego que mataria o fix->review.
_BOT_LOOP_ALLOWED = frozenset({("pull_request", "synchronize")})


def verify_signature(secret: str, body: bytes, signature_header: str) -> bool:
    if not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _is_for_fleet(obj: dict[str, object], trigger_label: str, bot_login: str) -> bool:
    """Opt-in: o fleet só age se a issue/PR tem o label-gatilho OU está atribuída ao bot.

    Sem label/bot configurados -> reage a tudo (compat). Com gente trabalhando junto, configure
    `trigger_label` (ex.: 'roboto') e/ou `bot_login` para NÃO mexer no que não é do fleet.
    """
    if not trigger_label and not bot_login:
        return True
    labels = obj.get("labels", [])
    names = (
        {x.get("name") for x in labels if isinstance(x, dict)}
        if isinstance(labels, list)
        else set()
    )
    assignees = obj.get("assignees", [])
    logins = (
        {x.get("login") for x in assignees if isinstance(x, dict)}
        if isinstance(assignees, list)
        else set()
    )
    return (bool(trigger_label) and trigger_label in names) or (
        bool(bot_login) and bot_login in logins
    )


def normalize_event(
    event_type: str,
    payload: dict[str, object],
    tenant: str,
    *,
    trigger_label: str = "",
    bot_login: str = "",
) -> Result[GithubEvent | None, Error]:
    """Mapeia evento do GitHub para `GithubEvent`. Não-acionável / não-do-fleet → `Ok(None)`."""
    try:
        # anti-loop: evento originado pelo próprio bot não re-dispara (salvo o loop desejado).
        if bot_login and _sender_login(payload) == bot_login:
            action = str(payload.get("action", ""))
            if (event_type, action) not in _BOT_LOOP_ALLOWED:
                return Ok[GithubEvent | None](None)
        if event_type == "issues" and payload.get("action") == "opened":
            issue = payload["issue"]
            assert isinstance(issue, dict)
            if not _is_for_fleet(issue, trigger_label, bot_login):
                return Ok[GithubEvent | None](None)  # issue de humano, sem gatilho -> ignora
            repo = _repo(payload)
            number = str(issue["number"])
            return Ok[GithubEvent | None](
                GithubEvent(
                    tenant=tenant,
                    repo=repo,
                    issue_id=number,
                    agent="triage",
                    idempotency_key=f"issues:opened:{repo}:{number}",
                )
            )
        if event_type == "pull_request":
            action = str(payload.get("action", ""))
            agent = _PR_ACTIONS.get(action)
            if agent is None:
                return Ok[GithubEvent | None](None)
            pr = _pull_request(payload)
            if not _is_for_fleet(pr, trigger_label, bot_login):
                return Ok[GithubEvent | None](None)  # PR de humano, sem gatilho -> ignora
            repo = _repo(payload)
            number = str(pr["number"])
            head = pr["head"]
            assert isinstance(head, dict)
            head_sha = str(head["sha"])
            return Ok[GithubEvent | None](
                GithubEvent(
                    tenant=tenant,
                    repo=repo,
                    issue_id=number,
                    agent=agent,
                    idempotency_key=f"pull_request:{action}:{repo}:{number}:{head_sha}",
                )
            )
        # review DISMISSED (#151): alguém removeu um review (ex.: tirou o nosso e subiu dado) → o
        # fleet re-revisa. idempotency pelo head_sha atual (não re-dispara no mesmo estado).
        if event_type == "pull_request_review" and str(payload.get("action", "")) == "dismissed":
            pr = _pull_request(payload)
            if not _is_for_fleet(pr, trigger_label, bot_login):
                return Ok[GithubEvent | None](None)
            repo = _repo(payload)
            number = str(pr["number"])
            head = pr["head"]
            assert isinstance(head, dict)
            head_sha = str(head["sha"])
            return Ok[GithubEvent | None](
                GithubEvent(
                    tenant=tenant,
                    repo=repo,
                    issue_id=number,
                    agent="review",
                    idempotency_key=f"pull_request_review:dismissed:{repo}:{number}:{head_sha}",
                )
            )
    except (KeyError, TypeError) as exc:
        return Err(Error("invalid", f"payload {event_type} malformado: {exc}"))
    return Ok[GithubEvent | None](None)


class WebhookIngestor(Protocol):
    """Seam forge-neutro de ingestão (Trilha Q, Q3 #458): o handler ``/webhook`` serve QUALQUER
    forge sem conhecer a forma dela. Cada forge implementa este par (verificação de autenticidade +
    normalização para o ``GithubEvent`` INTERNO que o orquestrador consome). O ``tenant`` e os
    filtros opt-in (``trigger_label``/``bot_login``) vêm do servidor (quem recebeu), nunca do
    payload (D21) — por isso moram no ingestor concreto, não na assinatura de ``parse``."""

    def verify(self, secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
        """``True`` se a entrega é autêntica (HMAC no GitHub; token flat no GitLab)."""
        ...

    def parse(
        self, headers: Mapping[str, str], payload: dict[str, object]
    ) -> Result[GithubEvent | None, Error]:
        """Mapeia a entrega (cabeçalhos + payload já desserializado) para o ``GithubEvent`` interno.
        Não-acionável / não-do-fleet → ``Ok(None)``; payload malformado → ``Err``."""
        ...


class GithubWebhookIngestor:
    """``WebhookIngestor`` do GitHub: embrulha EXATAMENTE ``verify_signature`` + ``normalize_event``
    de hoje (byte-idêntico). O tipo de evento vem do header ``X-GitHub-Event`` e a assinatura do
    ``X-Hub-Signature-256`` — nada da lógica de mapeamento muda."""

    def __init__(self, tenant: str, *, trigger_label: str = "", bot_login: str = "") -> None:
        self._tenant = tenant
        self._trigger_label = trigger_label
        self._bot_login = bot_login

    def verify(self, secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
        return verify_signature(secret, body, headers.get("x-hub-signature-256", ""))

    def parse(
        self, headers: Mapping[str, str], payload: dict[str, object]
    ) -> Result[GithubEvent | None, Error]:
        return normalize_event(
            headers.get("x-github-event", ""),
            payload,
            self._tenant,
            trigger_label=self._trigger_label,
            bot_login=self._bot_login,
        )


async def handle_webhook_for(
    ingestor: WebhookIngestor,
    *,
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    store: Store,
    now: datetime,
    repos: frozenset[str] = frozenset(),
) -> Result[Run | None, Error]:
    """Fluxo forge-neutro: ``ingestor.verify`` → parse JSON → ``ingestor.parse`` → filtro de repo →
    ``ingest`` idempotente. ``handle_webhook`` (GitHub) é um wrapper fino sobre esta função."""
    if not ingestor.verify(secret, body, headers):
        return Err(Error("invalid_signature", "assinatura do webhook inválida"))
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return Err(Error("invalid", "payload não-JSON"))
    normalized = ingestor.parse(headers, payload)
    if isinstance(normalized, Err):
        return Err(normalized.error)
    event = normalized.value
    if event is None:
        return Ok[Run | None](None)  # ignorado (202)
    if repos and event.repo not in repos:
        return Ok[Run | None](None)  # repo fora do escopo desta instância (D17)
    ingested = await ingest(store, event, now)
    if isinstance(ingested, Err):
        return Err(ingested.error)
    return Ok[Run | None](ingested.value)


async def handle_webhook(
    *,
    secret: str,
    tenant: str,
    event_type: str,
    signature: str,
    body: bytes,
    store: Store,
    now: datetime,
    repos: frozenset[str] = frozenset(),
    trigger_label: str = "",
    bot_login: str = "",
) -> Result[Run | None, Error]:
    """Wrapper GitHub (byte-idêntico ao de hoje): monta o ``GithubWebhookIngestor`` com os headers
    equivalentes e delega ao fluxo forge-neutro. Mantido para os chamadores/testes existentes."""
    ingestor = GithubWebhookIngestor(tenant, trigger_label=trigger_label, bot_login=bot_login)
    return await handle_webhook_for(
        ingestor,
        secret=secret,
        headers={"x-github-event": event_type, "x-hub-signature-256": signature},
        body=body,
        store=store,
        now=now,
        repos=repos,
    )


def _repo(payload: dict[str, object]) -> str:
    repository = payload["repository"]
    assert isinstance(repository, dict)
    return str(repository["full_name"])


def _pull_request(payload: dict[str, object]) -> dict[str, object]:
    pr = payload["pull_request"]
    assert isinstance(pr, dict)
    return pr


def _sender_login(payload: dict[str, object]) -> str:
    """Login de quem originou o evento (`payload.sender`); '' se ausente."""
    sender = payload.get("sender")
    return str(sender.get("login", "")) if isinstance(sender, dict) else ""
