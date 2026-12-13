"""Ingestão de webhook do GitLab (Trilha Q, Q3 #458): verify (token flat) + parse → GithubEvent.

Payloads modelados a partir dos shapes de docs.gitlab.com/ee/user/project/integrations/
webhook_events.html (object_kind + object_attributes; project.path_with_namespace; MR.iid/action/
last_commit.id; Issue.iid/action; Note.noteable_type + merge_request/issue embutidos).
"""

from __future__ import annotations

from roboto.issues.gitlab_webhook import GitlabWebhookIngestor
from roboto.result import Ok

_TOKEN = "glwh-token"


def _ing() -> GitlabWebhookIngestor:
    return GitlabWebhookIngestor("acme")


def test_verify_aceita_token_certo_rejeita_errado() -> None:
    ing = _ing()
    assert ing.verify(_TOKEN, b"{}", {"x-gitlab-token": _TOKEN}) is True
    assert ing.verify(_TOKEN, b"{}", {"x-gitlab-token": "errado"}) is False
    assert ing.verify(_TOKEN, b"{}", {}) is False  # sem header -> rejeita
    assert ing.verify("", b"{}", {"x-gitlab-token": ""}) is False  # sem segredo -> fail-closed


def test_parse_merge_request_hook_vira_review() -> None:
    payload: dict[str, object] = {
        "object_kind": "merge_request",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {
            "iid": 7,
            "action": "open",
            "state": "opened",
            "source_branch": "feat/x",
            "last_commit": {"id": "abc123"},
        },
    }
    result = _ing().parse({"x-gitlab-event": "Merge Request Hook"}, payload)
    assert isinstance(result, Ok)
    ev = result.value
    assert ev is not None
    assert ev.repo == "grp/app"
    assert ev.issue_id == "7"
    assert ev.agent == "review"
    assert ev.idempotency_key == "gitlab:merge_request:open:grp/app:7:abc123"


def test_parse_merge_request_action_nao_acionavel_e_none() -> None:
    payload: dict[str, object] = {
        "object_kind": "merge_request",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"iid": 7, "action": "merge", "last_commit": {"id": "x"}},
    }
    result = _ing().parse({"x-gitlab-event": "Merge Request Hook"}, payload)
    assert isinstance(result, Ok)
    assert result.value is None


def test_parse_issue_hook_vira_triage() -> None:
    payload: dict[str, object] = {
        "object_kind": "issue",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"iid": 42, "action": "open", "state": "opened"},
    }
    result = _ing().parse({"x-gitlab-event": "Issue Hook"}, payload)
    assert isinstance(result, Ok)
    ev = result.value
    assert ev is not None
    assert ev.repo == "grp/app"
    assert ev.issue_id == "42"
    assert ev.agent == "triage"
    assert ev.idempotency_key == "gitlab:issue:open:grp/app:42"


def test_parse_issue_hook_update_e_none() -> None:
    payload: dict[str, object] = {
        "object_kind": "issue",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"iid": 42, "action": "update"},
    }
    assert _ing().parse({"x-gitlab-event": "Issue Hook"}, payload).value is None  # type: ignore[union-attr]


def test_parse_note_hook_em_mr_dispara_review() -> None:
    payload: dict[str, object] = {
        "object_kind": "note",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"id": 555, "noteable_type": "MergeRequest"},
        "merge_request": {"iid": 9},
    }
    result = _ing().parse({"x-gitlab-event": "Note Hook"}, payload)
    assert isinstance(result, Ok)
    ev = result.value
    assert ev is not None
    assert ev.repo == "grp/app"
    assert ev.issue_id == "9"
    assert ev.agent == "review"
    assert ev.idempotency_key == "gitlab:note:mr:grp/app:9:555"


def test_parse_note_hook_em_issue_dispara_triage() -> None:
    payload: dict[str, object] = {
        "object_kind": "note",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"id": 777, "noteable_type": "Issue"},
        "issue": {"iid": 3},
    }
    result = _ing().parse({"x-gitlab-event": "Note Hook"}, payload)
    assert isinstance(result, Ok)
    ev = result.value
    assert ev is not None
    assert ev.issue_id == "3"
    assert ev.agent == "triage"
    assert ev.idempotency_key == "gitlab:note:issue:grp/app:3:777"


def test_parse_note_hook_em_commit_e_none() -> None:
    payload: dict[str, object] = {
        "object_kind": "note",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"id": 1, "noteable_type": "Commit"},
    }
    assert _ing().parse({"x-gitlab-event": "Note Hook"}, payload).value is None  # type: ignore[union-attr]


def test_parse_pipeline_hook_e_none_por_ora() -> None:
    # CI é lido por pull (checks_failed do forge); sem GithubEvent de CI p/ emitir aqui. TODO(Q4).
    payload: dict[str, object] = {
        "object_kind": "pipeline",
        "project": {"path_with_namespace": "grp/app"},
        "object_attributes": {"id": 100, "sha": "abc", "status": "failed"},
    }
    assert _ing().parse({"x-gitlab-event": "Pipeline Hook"}, payload).value is None  # type: ignore[union-attr]


def test_parse_evento_desconhecido_e_none() -> None:
    assert _ing().parse({"x-gitlab-event": "Push Hook"}, {}).value is None  # type: ignore[union-attr]


def test_parse_payload_malformado_e_err() -> None:
    # Merge Request Hook sem object_attributes -> Err("invalid"), não exceção.
    result = _ing().parse(
        {"x-gitlab-event": "Merge Request Hook"}, {"project": {"path_with_namespace": "grp/app"}}
    )
    assert result.is_err
