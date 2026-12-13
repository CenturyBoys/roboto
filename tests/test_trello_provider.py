"""P6 (#452) — TrelloIssueProvider por trás da porta IssueProvider.

Exercita a superfície inteira do ``IssueProvider`` contra um ``FakeTrelloClient`` que devolve JSON
cru no formato da Trello REST API — sem rede e sem credenciais. Garante que o adapter traduz
corretamente Trello↔canônico: card numa list de uma board → ``IssueId`` (``trello:<shortLink>``),
``desc`` → ``body`` (markdown direto), a **list** do card → ``StatusCanonico`` pelo de/para
injetado, labels do card por nome, ações de comentário → comentários, ``closed`` → estado, e a
inexistência de ligação nativa (§5) → ``Ok([])`` deliberado.
"""

from __future__ import annotations

from typing import Any

import pytest

from roboto.issues.port import Issue, IssueId, IssueRef, Provider, StatusCanonico
from roboto.issues.trello_provider import TrelloIssueProvider, TrelloJson
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

BOARD = "b1"
# card canônico de teste deste provedor: board b1, card shortLink "abc123" (idShort 1),
# "Card de teste Trello", na list "To Do", desc em markdown, um label ("backend") e um comentário
# ("primeiro comentário"). O id do card ("card1") é distinto do shortLink usado na identidade.
CARD = "abc123"


def _board_lists() -> list[dict[str, Any]]:
    """Lists da board de teste (Kanban comum), com ids e nomes."""
    return [
        {"id": "l_backlog", "name": "Backlog"},
        {"id": "l_todo", "name": "To Do"},
        {"id": "l_doing", "name": "Doing"},
        {"id": "l_review", "name": "Review"},
        {"id": "l_blocked", "name": "Blocked"},
        {"id": "l_done", "name": "Done"},
    ]


def _board_labels() -> list[dict[str, Any]]:
    """Labels da board de teste (id/name/color)."""
    return [
        {"id": "lbl_backend", "name": "backend", "color": "blue"},
        {"id": "lbl_human", "name": "needs-human", "color": "red"},
    ]


def _seed_card() -> dict[str, Any]:
    """JSON cru do card de teste no formato do Trello (GET /cards/{id})."""
    return {
        "id": "card1",
        "idShort": 1,
        "shortLink": CARD,
        "name": "Card de teste Trello",
        "desc": "Corpo do card em **markdown**.",
        "idList": "l_todo",
        "idBoard": BOARD,
        "closed": False,
        "idLabels": ["lbl_backend"],
        "labels": [{"id": "lbl_backend", "name": "backend", "color": "blue"}],
        "idMembers": [],
        "url": "https://trello.com/c/abc123",
    }


class FakeTrelloClient:
    """Fake do ``TrelloClient``: estado em memória semeado com a board b1 e o card ``abc123``, grava
    as chamadas de mutação. Devolve JSON cru no formato da Trello REST API."""

    def __init__(self) -> None:
        self.card: dict[str, Any] = _seed_card()
        self.lists: list[dict[str, Any]] = _board_lists()
        self.board_labels: list[dict[str, Any]] = _board_labels()
        self.comments: list[dict[str, Any]] = [
            {
                "id": "aa11bb22cc33dd44ee5500ff",
                "type": "commentCard",
                "date": "2026-01-01T00:00:00.000Z",
                "data": {"text": "primeiro comentário"},
            }
        ]
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self._serial = 1

    async def list_cards(self, board_id: str) -> Result[list[TrelloJson], Error]:
        self.calls.append(("list_cards", (board_id,)))
        return Ok([self.card] if not self.card.get("closed") else [])

    async def get_card(self, card_id: str) -> Result[TrelloJson, Error]:
        self.calls.append(("get_card", (card_id,)))
        if card_id not in (self.card["id"], self.card["shortLink"]):
            return Err(Error(kind="effect", message=f"card não encontrado: {card_id}"))
        return Ok(self.card)

    async def create_card(self, list_id: str, name: str, desc: str) -> Result[TrelloJson, Error]:
        self.calls.append(("create_card", (list_id, name, desc)))
        self._serial += 1
        short = f"new{self._serial}"
        return Ok(
            {
                "id": f"card{self._serial}",
                "idShort": self._serial,
                "shortLink": short,
                "name": name,
                "desc": desc,
                "idList": list_id,
                "idBoard": BOARD,
                "closed": False,
                "labels": [],
                "idMembers": [],
                "url": f"https://trello.com/c/{short}",
            }
        )

    async def update_card(self, card_id: str, fields: TrelloJson) -> Result[None, Error]:
        self.calls.append(("update_card", (card_id, dict(fields))))
        self.card.update(fields)
        return Ok(None)

    async def get_board_lists(self, board_id: str) -> Result[list[TrelloJson], Error]:
        self.calls.append(("get_board_lists", (board_id,)))
        return Ok(list(self.lists))

    async def add_comment(self, card_id: str, text: str) -> Result[None, Error]:
        self.calls.append(("add_comment", (card_id, text)))
        self._serial += 1
        self.comments.append(
            {
                "id": f"{self._serial:024x}",
                "type": "commentCard",
                "date": "2026-01-02T00:00:00.000Z",
                "data": {"text": text},
            }
        )
        return Ok(None)

    async def get_comments(self, card_id: str) -> Result[list[TrelloJson], Error]:
        self.calls.append(("get_comments", (card_id,)))
        return Ok(list(self.comments))

    async def add_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        self.calls.append(("add_label", (card_id, label_id)))
        if label_id not in self.card["idLabels"]:
            self.card["idLabels"].append(label_id)
            for lbl in self.board_labels:
                if lbl["id"] == label_id:
                    self.card["labels"].append(dict(lbl))
        return Ok(None)

    async def remove_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        self.calls.append(("remove_label", (card_id, label_id)))
        self.card["idLabels"] = [x for x in self.card["idLabels"] if x != label_id]
        self.card["labels"] = [x for x in self.card["labels"] if x["id"] != label_id]
        return Ok(None)

    async def get_board_labels(self, board_id: str) -> Result[list[TrelloJson], Error]:
        self.calls.append(("get_board_labels", (board_id,)))
        return Ok(list(self.board_labels))

    async def add_member(self, card_id: str, member: str) -> Result[None, Error]:
        self.calls.append(("add_member", (card_id, member)))
        self.card["idMembers"].append(member)
        return Ok(None)

    async def list_recent_comments(self, board_id: str) -> Result[list[TrelloJson], Error]:
        self.calls.append(("list_recent_comments", (board_id,)))
        return Ok(
            [
                {
                    "id": "aa11bb22cc33dd44ee5500ff",
                    "card_idShort": 1,
                    "data": {"text": "primeiro comentário"},
                }
            ]
        )


def _provider() -> tuple[TrelloIssueProvider, FakeTrelloClient]:
    client = FakeTrelloClient()
    return TrelloIssueProvider(client), client


@pytest.mark.asyncio
async def test_provider_identity_is_trello() -> None:
    provider, _ = _provider()
    assert provider.provider == Provider.TRELLO


@pytest.mark.asyncio
async def test_get_issue_maps_to_canonical() -> None:
    provider, _ = _provider()
    result = await provider.get_issue(IssueId(Provider.TRELLO, "", CARD))
    assert isinstance(result, Ok)
    issue = result.value
    assert isinstance(issue, Issue)
    assert issue.id == IssueId(Provider.TRELLO, "", CARD)
    assert issue.id.canonical() == "trello:abc123"
    assert IssueId.parse("trello:abc123") == issue.id  # round-trip
    assert issue.provider == Provider.TRELLO
    assert issue.title == "Card de teste Trello"
    assert issue.body == "Corpo do card em **markdown**."  # desc direto, sem conversão
    assert issue.status is StatusCanonico.TO_DO  # list "To Do" via de/para padrão
    assert issue.state == "open"  # closed=False
    assert issue.labels == ["backend"]


@pytest.mark.asyncio
async def test_list_open_issues_full_and_light() -> None:
    provider, _ = _provider()
    full = await provider.list_open_issues_full(BOARD)
    assert isinstance(full, Ok)
    assert full.value[0].title == "Card de teste Trello"
    assert full.value[0].status is StatusCanonico.TO_DO  # list resolvida p/ status
    light = await provider.list_open_issues(BOARD)
    assert isinstance(light, Ok)
    # o int é o idShort do card (1)
    assert light.value == [(1, "Card de teste Trello")]


@pytest.mark.asyncio
async def test_list_open_issues_excludes_archived() -> None:
    provider, client = _provider()
    client.card["closed"] = True
    full = await provider.list_open_issues_full(BOARD)
    assert isinstance(full, Ok) and full.value == []
    light = await provider.list_open_issues(BOARD)
    assert isinstance(light, Ok) and light.value == []


@pytest.mark.asyncio
async def test_list_recent_comments_fills_int_slots() -> None:
    provider, _ = _provider()
    recent = await provider.list_recent_comments(BOARD)
    assert isinstance(recent, Ok)
    comment_id, card_short, body = recent.value[0]
    # id hex → inteiro determinístico pelos últimos 8 dígitos hex ("ee5500ff").
    assert comment_id == int("ee5500ff", 16)
    assert card_short == 1  # idShort do card
    assert body == "primeiro comentário"


@pytest.mark.asyncio
async def test_create_issue_returns_canonical_ref_in_backlog_list() -> None:
    provider, client = _provider()
    result = await provider.create_issue(BOARD, "Novo card", "Descrição em md")
    assert isinstance(result, Ok)
    ref = result.value
    assert isinstance(ref, IssueRef)
    assert ref.id.provider == Provider.TRELLO
    assert ref.id.workspace == ""
    # o card foi criado na list mapeada para BACKLOG ("Backlog" → l_backlog).
    name, args = client.calls[-1]
    assert name == "create_card"
    list_id, title, desc = args
    assert list_id == "l_backlog" and title == "Novo card" and desc == "Descrição em md"


@pytest.mark.asyncio
async def test_update_issue_sets_name_and_desc() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    await provider.update_issue(iid, title="Novo título", body="Novo corpo")
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok)
    assert got.value.title == "Novo título"
    assert got.value.body == "Novo corpo"


@pytest.mark.asyncio
async def test_add_remove_label_by_name() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    await provider.add_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and set(labels.value) == {"backend", "needs-human"}
    await provider.remove_label(iid, "needs-human")
    labels = await provider.get_issue_labels(iid)
    assert isinstance(labels, Ok) and labels.value == ["backend"]


@pytest.mark.asyncio
async def test_add_label_unknown_name_is_err() -> None:
    provider, _ = _provider()
    # label que não existe na board → erro (o adapter não cria label avulso).
    result = await provider.add_label(IssueId(Provider.TRELLO, "", CARD), "inexistente")
    assert isinstance(result, Err) and result.error.kind == "effect"


@pytest.mark.asyncio
async def test_comment_and_get_comments() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    await provider.comment(iid, "um aviso do fleet")
    comments = await provider.get_comments(iid)
    assert isinstance(comments, Ok)
    assert comments.value == ["primeiro comentário", "um aviso do fleet"]


@pytest.mark.asyncio
async def test_set_status_moves_card_to_mapped_list() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    result = await provider.set_status(iid, StatusCanonico.IN_PROGRESS)
    assert isinstance(result, Ok)
    # moveu o card para a list mapeada ("Doing" → l_doing) via PUT idList.
    assert ("update_card", (CARD, {"idList": "l_doing"})) in client.calls
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.status is StatusCanonico.IN_PROGRESS


@pytest.mark.asyncio
async def test_set_status_without_mapping_is_err() -> None:
    provider, _ = _provider()
    # WAITING não está no de/para padrão → erro de valor (não move às cegas).
    result = await provider.set_status(
        IssueId(Provider.TRELLO, "", CARD), StatusCanonico.WAITING
    )
    assert isinstance(result, Err) and result.error.kind == "invalid_signature"


@pytest.mark.asyncio
async def test_set_issue_state_closed_archives_card() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    result = await provider.set_issue_state(iid, "closed")
    assert isinstance(result, Ok)
    # arquivou o card (PUT closed=true).
    assert ("update_card", (CARD, {"closed": True})) in client.calls
    state = await provider.get_issue_state(iid)
    assert isinstance(state, Ok) and state.value == "closed"


@pytest.mark.asyncio
async def test_native_issue_links_degrades_intentionally() -> None:
    provider, client = _provider()
    # §5: Trello não tem ligação nativa → Ok([]) DELIBERADO, sem sequer tocar o client.
    result = await provider.native_issue_links(BOARD, [IssueId(Provider.TRELLO, "", CARD)])
    assert isinstance(result, Ok) and result.value == []
    assert client.calls == []  # nenhuma chamada: é decisão, não stub-gap


@pytest.mark.asyncio
async def test_add_assignee_adds_member() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.TRELLO, "", CARD)
    result = await provider.add_assignee(iid, "user42")
    assert isinstance(result, Ok)
    assert ("add_member", (CARD, "user42")) in client.calls
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.assignees == ["user42"]


@pytest.mark.asyncio
async def test_custom_status_map_overrides_default() -> None:
    client = FakeTrelloClient()
    # board em português: a list "A fazer" mapeia para TO_DO.
    client.lists = [{"id": "l_todo", "name": "A fazer"}, {"id": "l_done", "name": "Feito"}]
    provider = TrelloIssueProvider(
        client,
        status_map={"A fazer": StatusCanonico.TO_DO, "Feito": StatusCanonico.DONE},
    )
    got = await provider.get_issue(IssueId(Provider.TRELLO, "", CARD))
    assert isinstance(got, Ok)
    assert got.value.status is StatusCanonico.TO_DO  # list "A fazer" via de/para custom


@pytest.mark.asyncio
async def test_get_issue_missing_card_is_err() -> None:
    provider, _ = _provider()
    result = await provider.get_issue(IssueId(Provider.TRELLO, "", "zzz999"))
    assert isinstance(result, Err) and result.error.kind == "effect"
