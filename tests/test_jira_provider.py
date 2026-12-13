"""P4 (#450) — JiraIssueProvider por trás da porta IssueProvider.

Exercita a superfície inteira do ``IssueProvider`` contra um ``FakeJiraClient`` que devolve JSON
cru no formato da Jira Cloud REST API v3 — sem rede e sem credenciais. Garante que o adapter traduz
corretamente Jira↔canônico: chave ``PROJ-123`` → ``IssueId``, corpo ADF → texto, status de workflow
→ ``StatusCanonico`` pelo de/para injetado, ``set_status`` → a TRANSIÇÃO certa, e ``issuelinks`` →
arestas canônicas. Também unit-testa o round-trip do conversor ADF.
"""

from __future__ import annotations

from typing import Any

import pytest

from roboto.issues.jira_provider import (
    JiraIssueProvider,
    JiraJson,
    adf_to_text,
    text_to_adf,
)
from roboto.issues.port import Issue, IssueId, IssueRef, Provider, StatusCanonico
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

PROJECT = "PROJ"
# issue canônica de teste deste provedor: PROJ-1, "Issue de teste Jira", status "To Do",
# uma label, um comentário e uma ligação "is blocked by" → PROJ-2.
TEST_KEY = "PROJ-1"


def _adf(text: str) -> dict[str, Any]:
    return text_to_adf(text)


def _seed_issue() -> dict[str, Any]:
    """JSON cru da issue de teste no formato do Jira (GET /issue/{key})."""
    return {
        "id": "10001",
        "key": TEST_KEY,
        "self": f"https://x.atlassian.net/rest/api/3/issue/{TEST_KEY}",
        "fields": {
            "summary": "Issue de teste Jira",
            "description": _adf("Corpo da issue em ADF."),
            "status": {"name": "To Do", "statusCategory": {"key": "new"}},
            "labels": ["backend"],
            "assignee": None,
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
                    "inwardIssue": {"key": "PROJ-2"},
                }
            ],
        },
    }


class FakeJiraClient:
    """Fake do ``JiraClient``: estado em memória semeado com PROJ-1, grava as chamadas de mutação.
    Devolve JSON cru no formato da Jira Cloud REST API v3."""

    def __init__(self) -> None:
        self.issue: dict[str, Any] = _seed_issue()
        self.comments: list[dict[str, Any]] = [{"id": "9001", "body": _adf("primeiro comentário")}]
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self._serial = 1
        # transições válidas a partir de "To Do": → In Progress (name) e → Done (categoria done).
        self.transitions: list[dict[str, Any]] = [
            {"id": "11", "name": "Começar", "to": {"name": "In Progress",
                                                   "statusCategory": {"key": "indeterminate"}}},
            {"id": "31", "name": "Concluir", "to": {"name": "Done",
                                                    "statusCategory": {"key": "done"}}},
        ]

    async def search_issues(
        self, project: str, jql: str, limit: int
    ) -> Result[list[JiraJson], Error]:
        self.calls.append(("search_issues", (project, jql, limit)))
        return Ok([self.issue])

    async def get_issue(self, key: str) -> Result[JiraJson, Error]:
        self.calls.append(("get_issue", (key,)))
        if key != self.issue["key"]:
            return Err(Error(kind="effect", message="404"))
        return Ok(self.issue)

    async def create_issue(self, project: str, fields: JiraJson) -> Result[JiraJson, Error]:
        self.calls.append(("create_issue", (project, fields)))
        self._serial += 1
        key = f"{project}-{self._serial}"
        return Ok({"id": str(10000 + self._serial), "key": key,
                   "self": f"https://x.atlassian.net/rest/api/3/issue/{key}"})

    async def update_issue(self, key: str, fields: JiraJson) -> Result[None, Error]:
        self.calls.append(("update_issue", (key, fields)))
        # aplica no estado local para o round-trip de get ver o efeito.
        payload = fields.get("fields")
        if isinstance(payload, dict):
            self.issue["fields"].update(payload)
        update = fields.get("update")
        if isinstance(update, dict) and "labels" in update:
            labels = list(self.issue["fields"].get("labels") or [])
            for op in update["labels"]:
                if "add" in op and op["add"] not in labels:
                    labels.append(op["add"])
                if "remove" in op and op["remove"] in labels:
                    labels.remove(op["remove"])
            self.issue["fields"]["labels"] = labels
        return Ok(None)

    async def get_transitions(self, key: str) -> Result[list[JiraJson], Error]:
        self.calls.append(("get_transitions", (key,)))
        return Ok(self.transitions)

    async def transition_issue(self, key: str, transition_id: str) -> Result[None, Error]:
        self.calls.append(("transition_issue", (key, transition_id)))
        # aplica o destino da transição no status local.
        for transition in self.transitions:
            if transition["id"] == transition_id:
                self.issue["fields"]["status"] = transition["to"]
        return Ok(None)

    async def add_comment(self, key: str, body: JiraJson) -> Result[None, Error]:
        self.calls.append(("add_comment", (key, body)))
        self.comments.append({"id": "9002", "body": body.get("body")})
        return Ok(None)

    async def get_comments(self, key: str) -> Result[list[JiraJson], Error]:
        self.calls.append(("get_comments", (key,)))
        return Ok(self.comments)

    async def assign(self, key: str, account: str) -> Result[None, Error]:
        self.calls.append(("assign", (key, account)))
        self.issue["fields"]["assignee"] = {"accountId": account, "displayName": account}
        return Ok(None)

    async def list_recent_comments(self, project: str) -> Result[list[JiraJson], Error]:
        self.calls.append(("list_recent_comments", (project,)))
        return Ok([{"id": "9001", "issueKey": TEST_KEY, "body": _adf("oi")}])


def _provider() -> tuple[JiraIssueProvider, FakeJiraClient]:
    client = FakeJiraClient()
    return JiraIssueProvider(client), client


@pytest.mark.asyncio
async def test_provider_identity_is_jira() -> None:
    provider, _ = _provider()
    assert provider.provider == Provider.JIRA


@pytest.mark.asyncio
async def test_get_issue_maps_to_canonical() -> None:
    provider, _ = _provider()
    result = await provider.get_issue(IssueId(Provider.JIRA, "", TEST_KEY))
    assert isinstance(result, Ok)
    issue = result.value
    assert isinstance(issue, Issue)
    assert issue.id == IssueId(Provider.JIRA, "", TEST_KEY)
    assert issue.id.canonical() == "jira:PROJ-1"
    assert issue.provider == Provider.JIRA
    assert issue.title == "Issue de teste Jira"
    assert issue.body == "Corpo da issue em ADF."  # ADF achatado em texto
    assert issue.status is StatusCanonico.TO_DO  # "To Do" via de/para padrão
    assert issue.state == "open"  # categoria "new" != done
    assert issue.labels == ["backend"]


@pytest.mark.asyncio
async def test_list_open_issues_full_and_light() -> None:
    provider, _ = _provider()
    full = await provider.list_open_issues_full(PROJECT)
    assert isinstance(full, Ok)
    assert full.value[0].title == "Issue de teste Jira"
    light = await provider.list_open_issues(PROJECT)
    assert isinstance(light, Ok)
    # o int é a parte numérica da chave (PROJ-1 → 1)
    assert light.value == [(1, "Issue de teste Jira")]


@pytest.mark.asyncio
async def test_list_recent_comments_fills_int_slots() -> None:
    provider, _ = _provider()
    recent = await provider.list_recent_comments(PROJECT)
    assert isinstance(recent, Ok)
    comment_id, issue_number, body = recent.value[0]
    assert comment_id == 9001  # id do comentário no Jira
    assert issue_number == 1  # parte numérica da chave
    assert body == "oi"


@pytest.mark.asyncio
async def test_create_issue_returns_canonical_ref() -> None:
    provider, client = _provider()
    result = await provider.create_issue(PROJECT, "Nova", "Descrição")
    assert isinstance(result, Ok)
    ref = result.value
    assert isinstance(ref, IssueRef)
    assert ref.id == IssueId(Provider.JIRA, "", "PROJ-2")
    assert ref.url.endswith("/PROJ-2")
    # o corpo foi mandado como ADF (não markdown cru)
    _, (_, sent) = client.calls[-1]
    assert isinstance(sent, dict)
    assert sent["fields"]["description"]["type"] == "doc"
    assert sent["fields"]["project"]["key"] == PROJECT


@pytest.mark.asyncio
async def test_update_and_labels_round_trip() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    await provider.update_issue(iid, title="Novo título", body="Novo corpo")
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok)
    assert got.value.title == "Novo título"
    assert got.value.body == "Novo corpo"

    await provider.add_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and set(labels.value) == {"backend", "needs-human"}
    await provider.remove_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and labels.value == ["backend"]


@pytest.mark.asyncio
async def test_comment_and_get_comments() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    await provider.comment(iid, "um aviso do fleet")
    comments = await provider.get_comments(iid)
    assert isinstance(comments, Ok)
    assert comments.value == ["primeiro comentário", "um aviso do fleet"]


@pytest.mark.asyncio
async def test_set_status_picks_matching_transition() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    result = await provider.set_status(iid, StatusCanonico.IN_PROGRESS)
    assert isinstance(result, Ok)
    # achou a transição cujo to.name == "In Progress" (id 11) — não a de Done.
    assert ("transition_issue", (TEST_KEY, "11")) in client.calls
    # e o status local reflete a transição aplicada.
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.status is StatusCanonico.IN_PROGRESS


@pytest.mark.asyncio
async def test_set_status_without_mapping_is_err() -> None:
    provider, _ = _provider()
    # WAITING não está no de/para padrão → erro de valor (não transiciona às cegas).
    result = await provider.set_status(IssueId(Provider.JIRA, "", TEST_KEY), StatusCanonico.WAITING)
    assert isinstance(result, Err) and result.error.kind == "invalid_signature"


@pytest.mark.asyncio
async def test_set_issue_state_closed_transitions_to_done_category() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    result = await provider.set_issue_state(iid, "closed")
    assert isinstance(result, Ok)
    # escolheu a transição cuja categoria de destino é "done" (id 31).
    assert ("transition_issue", (TEST_KEY, "31")) in client.calls
    state = await provider.get_issue_state(iid)
    assert isinstance(state, Ok) and state.value == "closed"


@pytest.mark.asyncio
async def test_native_issue_links_maps_blocked_by() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    result = await provider.native_issue_links(PROJECT, [iid])
    assert isinstance(result, Ok)
    source, target, kind = result.value[0]
    # "is blocked by" PROJ-2 → aresta depends-on do bloqueador (PROJ-2) para o dependente (PROJ-1).
    assert source == IssueId(Provider.JIRA, "", "PROJ-2")
    assert target == iid
    assert kind == "depends-on"


@pytest.mark.asyncio
async def test_native_issue_links_degrades_when_no_links() -> None:
    provider, client = _provider()
    client.issue["fields"]["issuelinks"] = []
    result = await provider.native_issue_links(PROJECT, [IssueId(Provider.JIRA, "", TEST_KEY)])
    assert isinstance(result, Ok) and result.value == []


@pytest.mark.asyncio
async def test_add_assignee() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.JIRA, "", TEST_KEY)
    result = await provider.add_assignee(iid, "557058:abc")
    assert isinstance(result, Ok)
    assert ("assign", (TEST_KEY, "557058:abc")) in client.calls
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.assignees == ["557058:abc"]


@pytest.mark.asyncio
async def test_custom_status_map_overrides_default() -> None:
    from roboto.issues.jira_provider import JiraIssueProvider as _P

    client = FakeJiraClient()
    client.issue["fields"]["status"] = {"name": "Em andamento",
                                        "statusCategory": {"key": "indeterminate"}}
    provider = _P(client, status_map={"Em andamento": StatusCanonico.IN_PROGRESS})
    got = await provider.get_issue(IssueId(Provider.JIRA, "", TEST_KEY))
    assert isinstance(got, Ok) and got.value.status is StatusCanonico.IN_PROGRESS


def test_adf_round_trip_preserves_paragraphs() -> None:
    text = "Primeira linha.\nSegunda linha."
    adf = text_to_adf(text)
    assert adf["type"] == "doc" and adf["version"] == 1
    assert len(adf["content"]) == 2
    assert adf["content"][0]["content"][0]["text"] == "Primeira linha."
    assert adf_to_text(adf) == text


def test_adf_to_text_empty_and_none() -> None:
    assert adf_to_text(None) == ""
    assert adf_to_text({"type": "doc", "version": 1, "content": []}) == ""
