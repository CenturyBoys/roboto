"""Ingestão de webhook do GitLab (Trilha Q, Q3 #458): verifica o token flat e normaliza o evento
GitLab para o MESMO ``GithubEvent`` interno que o orquestrador já consome.

Fica ao lado do ``gitlab_forge.py`` (mesma "casa" do forge GitLab) e implementa o seam
``WebhookIngestor`` definido em ``roboto.github.webhook``. Diferenças vs. o GitHub:

- Autenticidade: o GitLab manda um token FLAT (segredo compartilhado) no header ``X-Gitlab-Token`` —
  comparação constante-no-tempo com o segredo, NÃO é HMAC do corpo.
- Tipo de evento: vem do header ``X-Gitlab-Event`` (``Merge Request Hook``/``Issue Hook``/
  ``Note Hook``/``Pipeline Hook``). O payload difere do GitHub (``object_kind`` +
  ``object_attributes``); os campos lidos são os conferidos na doc acima.

Mapeamento (shapes conferidos em docs.gitlab.com/ee/user/project/integrations/webhook_events.html):

- ``Merge Request Hook`` → equivalente ao ``pull_request`` do GitHub: ``object_attributes.action``
  ∈ ``open``/``reopen``/``update`` vira o agente ``review`` (os demais — ``close``/``merge``/
  ``approval`` etc. — são não-acionáveis → ``Ok(None)``). repo = ``project.path_with_namespace``;
  number = o ``iid`` do MR; head_sha = ``object_attributes.last_commit.id``.
- ``Issue Hook`` → equivalente ao ``issues/opened`` do GitHub: ``action == "open"`` vira
  ``triage``; demais → ``Ok(None)``. repo = project path; number = ``iid``.
- ``Note Hook`` (comentário) → gatilho de comentário: note em MR re-dispara ``review`` (do iid do
  MR embutido); note em issue → ``triage`` (do iid da issue embutida). Outros → ``Ok(None)``.
- ``Pipeline Hook`` (CI) → ``Ok(None)`` POR ORA. O orquestrador lê o CI por PULL (``checks_failed``
  do forge), não por evento empurrado — logo não há ``GithubEvent`` de CI p/ emitir aqui.
  TODO(Q4 #459): se o adapter de leitura de CI passar a consumir um gatilho push, mapear aqui.

Fiação REAL do token (``GITLAB_WEBHOOK_TOKEN`` no boot → ``Config``) é a Q5 (#460); aqui o ingestor
só recebe o segredo que o handler passar.
"""

from __future__ import annotations

import hmac
from collections.abc import Mapping

from roboto.orchestrator.model import Error, GithubEvent
from roboto.result import Err, Ok, Result

# ação do MR (GitLab) -> agente interno. Só as que NASCEM/ATUALIZAM código acionam review; o resto
# (close/merge/approval/unapproval/approved/unapproved) é não-acionável -> Ok(None).
_MR_ACTIONS: frozenset[str] = frozenset({"open", "reopen", "update"})


class GitlabWebhookIngestor:
    """``WebhookIngestor`` do GitLab (ver docstring do módulo). ``tenant`` vem do servidor (D21); os
    filtros opt-in não têm equivalente direto no payload do GitLab, então ficam fora deste seam —
    gatear por label/assignee no GitLab é trabalho futuro (o GitHub mantém o seu, sem regressão)."""

    def __init__(self, tenant: str) -> None:
        self._tenant = tenant

    def verify(self, secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
        # GitLab: token FLAT compartilhado no header (não HMAC do corpo). Comparação constante-no-
        # tempo p/ não vazar o segredo por timing. ``body`` é ignorado (o GitLab não assina corpo).
        token = headers.get("x-gitlab-token", "")
        if not secret:
            return False  # sem segredo configurado -> recusa (não aceita qualquer entrega)
        return hmac.compare_digest(secret, token)

    def parse(
        self, headers: Mapping[str, str], payload: dict[str, object]
    ) -> Result[GithubEvent | None, Error]:
        event = headers.get("x-gitlab-event", "")
        try:
            if event == "Merge Request Hook":
                return self._merge_request(payload)
            if event == "Issue Hook":
                return self._issue(payload)
            if event == "Note Hook":
                return self._note(payload)
            # Pipeline Hook e demais: não-acionáveis neste seam (CI é lido por pull). TODO(Q4 #459).
        except (KeyError, TypeError) as exc:
            return Err(Error("invalid", f"payload gitlab {event!r} malformado: {exc}"))
        return Ok[GithubEvent | None](None)

    def _merge_request(self, payload: dict[str, object]) -> Result[GithubEvent | None, Error]:
        attrs = _attrs(payload)
        action = str(attrs.get("action", ""))
        if action not in _MR_ACTIONS:
            return Ok[GithubEvent | None](None)
        repo = _project_path(payload)
        iid = str(attrs["iid"])
        head_sha = _last_commit_sha(attrs)
        return Ok[GithubEvent | None](
            GithubEvent(
                tenant=self._tenant,
                repo=repo,
                issue_id=iid,
                agent="review",
                idempotency_key=f"gitlab:merge_request:{action}:{repo}:{iid}:{head_sha}",
            )
        )

    def _issue(self, payload: dict[str, object]) -> Result[GithubEvent | None, Error]:
        attrs = _attrs(payload)
        if str(attrs.get("action", "")) != "open":
            return Ok[GithubEvent | None](None)
        repo = _project_path(payload)
        iid = str(attrs["iid"])
        return Ok[GithubEvent | None](
            GithubEvent(
                tenant=self._tenant,
                repo=repo,
                issue_id=iid,
                agent="triage",
                idempotency_key=f"gitlab:issue:open:{repo}:{iid}",
            )
        )

    def _note(self, payload: dict[str, object]) -> Result[GithubEvent | None, Error]:
        attrs = _attrs(payload)
        noteable = str(attrs.get("noteable_type", ""))
        repo = _project_path(payload)
        note_id = str(attrs.get("id", ""))  # id da note -> idempotência (1 gatilho por comentário)
        if noteable == "MergeRequest":
            mr = _sub(payload, "merge_request")
            iid = str(mr["iid"])
            return Ok[GithubEvent | None](
                GithubEvent(
                    tenant=self._tenant,
                    repo=repo,
                    issue_id=iid,
                    agent="review",
                    idempotency_key=f"gitlab:note:mr:{repo}:{iid}:{note_id}",
                )
            )
        if noteable == "Issue":
            issue = _sub(payload, "issue")
            iid = str(issue["iid"])
            return Ok[GithubEvent | None](
                GithubEvent(
                    tenant=self._tenant,
                    repo=repo,
                    issue_id=iid,
                    agent="triage",
                    idempotency_key=f"gitlab:note:issue:{repo}:{iid}:{note_id}",
                )
            )
        return Ok[GithubEvent | None](None)  # note em commit/snippet -> não-acionável


def _attrs(payload: dict[str, object]) -> dict[str, object]:
    attrs = payload["object_attributes"]
    assert isinstance(attrs, dict)
    return attrs


def _sub(payload: dict[str, object], key: str) -> dict[str, object]:
    sub = payload[key]
    assert isinstance(sub, dict)
    return sub


def _project_path(payload: dict[str, object]) -> str:
    project = payload["project"]
    assert isinstance(project, dict)
    return str(project["path_with_namespace"])


def _last_commit_sha(attrs: dict[str, object]) -> str:
    """``object_attributes.last_commit.id`` (head do source_branch); "" se ausente."""
    last_commit = attrs.get("last_commit")
    return str(last_commit.get("id", "")) if isinstance(last_commit, dict) else ""
