"""Fatia 0 (P0 #446) — modelo canônico de issue + porta IssueProvider.

Testa o que é PURO e determinístico: round-trip de ``IssueId`` (inclusive retrocompat do número nu
legado do GitHub), rótulo curto por provedor, e o de/para entre ``StatusCanonico`` e a label
``status:*`` do GitHub. A conformidade dos adapters concretos vem nas fatias seguintes.
"""

from __future__ import annotations

import pytest

from roboto.app.issue_state import status_canonico
from roboto.issues.port import (
    IssueId,
    Provider,
    StatusCanonico,
    from_github_label,
    to_github_label,
)
from roboto.orchestrator.model import RunState


@pytest.mark.parametrize(
    "canonical",
    [
        "gh:CenturyBoys/roboto#442",
        "native:CenturyBoys/roboto#87",
        "jira:PROJ-123",
        "monday:1234567890/987654321",
        "trello:aB3xYz01",
    ],
)
def test_issue_id_roundtrip(canonical: str) -> None:
    assert IssueId.parse(canonical).canonical() == canonical


def test_issue_id_github_parts() -> None:
    issue_id = IssueId.parse("gh:CenturyBoys/roboto#442")
    assert issue_id.provider == Provider.GITHUB
    assert issue_id.workspace == "CenturyBoys/roboto"
    assert issue_id.key == "442"
    assert issue_id.number == 442
    assert issue_id.is_github
    assert issue_id.short_label() == "#442"


def test_issue_id_jira_has_no_workspace() -> None:
    issue_id = IssueId.parse("jira:PROJ-123")
    assert issue_id.provider == Provider.JIRA
    assert issue_id.workspace == ""
    assert issue_id.key == "PROJ-123"
    assert not issue_id.is_github
    assert issue_id.short_label() == "PROJ-123"


def test_issue_id_legacy_bare_number_is_github() -> None:
    # `run.issue_id` legado guardava só o número — tem de ser lido como GitHub no repo default.
    assert IssueId.parse("442", default_repo="org/app") == IssueId.github("org/app", 442)
    assert IssueId.parse("#442", default_repo="org/app").canonical() == "gh:org/app#442"


def test_issue_id_constructors_strip_hash() -> None:
    assert IssueId.github("org/app", "#5").key == "5"
    assert IssueId.native("org/app", 5).canonical() == "native:org/app#5"


@pytest.mark.parametrize("status", list(StatusCanonico))
def test_github_label_roundtrip(status: StatusCanonico) -> None:
    assert from_github_label(to_github_label(status)) is status


def test_github_label_shape_and_unknown() -> None:
    assert to_github_label(StatusCanonico.IN_PROGRESS) == "status:in-progress"
    assert from_github_label("status:in-progress") is StatusCanonico.IN_PROGRESS
    assert from_github_label("needs-human") is None
    assert from_github_label("status:bogus") is None


def test_status_canonico_matches_legacy_projection() -> None:
    # o mapeamento canônico tem de bater com os labels que o fleet já projetava.
    assert status_canonico("impl", RunState.VERIFYING) is StatusCanonico.IN_REVIEW
    assert status_canonico("refine", RunState.DONE) is StatusCanonico.TO_DO
    assert status_canonico("impl", RunState.WAITING) is StatusCanonico.WAITING
    assert status_canonico("impl", RunState.FAILED) is StatusCanonico.FAILED
    assert status_canonico("triage", RunState.QUEUED) is None
