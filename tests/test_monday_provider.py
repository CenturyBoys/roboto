"""P5 (#451) — MondayIssueProvider por trás da porta IssueProvider.

Exercita a superfície inteira do ``IssueProvider`` contra um ``FakeMondayClient`` que devolve JSON
cru no formato da monday GraphQL API — sem rede e sem credenciais. Garante que o adapter traduz
corretamente monday↔canônico: item numa board → ``IssueId`` (``monday:<board>/<item>``), coluna
long-text → ``body``, coluna de status → ``StatusCanonico`` pelo de/para injetado, labels na coluna
de tags (CSV), updates → comentários, e subitem/dependência → arestas canônicas.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from roboto.issues.monday_provider import MondayIssueProvider, MondayJson
from roboto.issues.port import Issue, IssueId, IssueRef, Provider, StatusCanonico
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

BOARD = "123"
# item canônico de teste deste provedor: board 123 / item 1001, "Item de teste Monday",
# status "To Do", uma tag ("backend"), corpo na coluna long_text, um update ("primeiro update"),
# um subitem (2001) e uma dependência (1002) — exercita links nativos.
ITEM = "1001"


def _columns(status: str, tags: str, body: str, *, person: str = "") -> list[dict[str, Any]]:
    """Monta o ``column_values`` cru do monday (id/text/value/type por coluna)."""
    return [
        {"id": "status", "type": "status", "text": status, "value": json.dumps({"label": status})},
        {"id": "tags", "type": "tags", "text": tags, "value": ""},
        {"id": "long_text", "type": "long_text", "text": body, "value": ""},
        {"id": "person", "type": "people", "text": person, "value": ""},
        {
            "id": "deps",
            "type": "dependency",
            "text": "",
            "value": json.dumps({"linkedPulseIds": [{"linkedPulseId": 1002}]}),
        },
    ]


def _seed_item() -> dict[str, Any]:
    """JSON cru do item de teste no formato do monday (items(ids){...})."""
    return {
        "id": ITEM,
        "name": "Item de teste Monday",
        "column_values": _columns("To Do", "backend", "Corpo do item na coluna long_text."),
        "subitems": [{"id": "2001", "name": "Subitem de teste"}],
        "updates": [{"id": "9001", "body": "<p>x</p>", "text_body": "primeiro update"}],
    }


class FakeMondayClient:
    """Fake do ``MondayClient``: estado em memória semeado com board 123 / item 1001, grava as
    chamadas de mutação. Devolve JSON cru no formato da monday GraphQL API."""

    def __init__(self) -> None:
        self.item: dict[str, Any] = _seed_item()
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self._serial = 1001

    def _col(self, column_id: str) -> dict[str, Any]:
        for col in self.item["column_values"]:
            if col["id"] == column_id:
                return col
        col = {"id": column_id, "type": "text", "text": "", "value": ""}
        self.item["column_values"].append(col)
        return col

    async def items_page(
        self, board_id: str, limit: int, query_params: MondayJson | None
    ) -> Result[list[MondayJson], Error]:
        self.calls.append(("items_page", (board_id, limit, query_params)))
        return Ok([self.item])

    async def get_item(self, item_id: str) -> Result[MondayJson | None, Error]:
        self.calls.append(("get_item", (item_id,)))
        if item_id != self.item["id"]:
            return Ok(None)
        return Ok(self.item)

    async def create_item(
        self, board_id: str, name: str, column_values: MondayJson
    ) -> Result[MondayJson, Error]:
        self.calls.append(("create_item", (board_id, name, column_values)))
        self._serial += 1
        return Ok({"id": str(self._serial), "name": name})

    async def change_simple_column_value(
        self, board_id: str, item_id: str, column_id: str, value: str
    ) -> Result[None, Error]:
        self.calls.append(("change_simple_column_value", (board_id, item_id, column_id, value)))
        if column_id == "name":
            self.item["name"] = value
        else:
            self._col(column_id)["text"] = value
        return Ok(None)

    async def change_column_value(
        self, board_id: str, item_id: str, column_id: str, value: MondayJson
    ) -> Result[None, Error]:
        self.calls.append(("change_column_value", (board_id, item_id, column_id, value)))
        return Ok(None)

    async def create_update(self, item_id: str, body: str) -> Result[MondayJson, Error]:
        self.calls.append(("create_update", (item_id, body)))
        update = {"id": "9002", "body": body, "text_body": body}
        self.item["updates"].append(update)
        return Ok(update)

    async def get_updates(self, item_id: str) -> Result[list[MondayJson], Error]:
        self.calls.append(("get_updates", (item_id,)))
        return Ok(list(self.item["updates"]))

    async def list_recent_updates(self, board_id: str) -> Result[list[MondayJson], Error]:
        self.calls.append(("list_recent_updates", (board_id,)))
        return Ok([{"id": "9001", "item_id": ITEM, "text_body": "primeiro update"}])


def _provider() -> tuple[MondayIssueProvider, FakeMondayClient]:
    client = FakeMondayClient()
    return MondayIssueProvider(client), client


@pytest.mark.asyncio
async def test_provider_identity_is_monday() -> None:
    provider, _ = _provider()
    assert provider.provider == Provider.MONDAY


@pytest.mark.asyncio
async def test_get_issue_maps_to_canonical() -> None:
    provider, _ = _provider()
    result = await provider.get_issue(IssueId(Provider.MONDAY, BOARD, ITEM))
    assert isinstance(result, Ok)
    issue = result.value
    assert isinstance(issue, Issue)
    assert issue.id == IssueId(Provider.MONDAY, BOARD, ITEM)
    assert issue.id.canonical() == "monday:123/1001"
    assert IssueId.parse("monday:123/1001") == issue.id  # round-trip
    assert issue.provider == Provider.MONDAY
    assert issue.title == "Item de teste Monday"
    assert issue.body == "Corpo do item na coluna long_text."  # coluna long_text configurada
    assert issue.status is StatusCanonico.TO_DO  # "To Do" via de/para padrão
    assert issue.state == "open"  # status != DONE
    assert issue.labels == ["backend"]


@pytest.mark.asyncio
async def test_list_open_issues_full_and_light() -> None:
    provider, _ = _provider()
    full = await provider.list_open_issues_full(BOARD)
    assert isinstance(full, Ok)
    assert full.value[0].title == "Item de teste Monday"
    light = await provider.list_open_issues(BOARD)
    assert isinstance(light, Ok)
    # o int é o id numérico do item (1001)
    assert light.value == [(1001, "Item de teste Monday")]


@pytest.mark.asyncio
async def test_list_recent_comments_fills_int_slots() -> None:
    provider, _ = _provider()
    recent = await provider.list_recent_comments(BOARD)
    assert isinstance(recent, Ok)
    update_id, item_id, body = recent.value[0]
    assert update_id == 9001  # id do update no monday
    assert item_id == 1001  # id do item
    assert body == "primeiro update"


@pytest.mark.asyncio
async def test_create_issue_returns_canonical_ref() -> None:
    provider, client = _provider()
    result = await provider.create_issue(BOARD, "Nova", "Descrição")
    assert isinstance(result, Ok)
    ref = result.value
    assert isinstance(ref, IssueRef)
    assert ref.id == IssueId(Provider.MONDAY, BOARD, "1002")
    # o item foi criado na board certa, com o corpo na coluna long_text configurada
    name, args = client.calls[-1]
    assert name == "create_item"
    board, title, column_values = args
    assert board == BOARD and title == "Nova"
    assert column_values["long_text"] == "Descrição"


@pytest.mark.asyncio
async def test_update_and_labels_round_trip() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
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
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
    await provider.comment(iid, "um aviso do fleet")
    comments = await provider.get_comments(iid)
    assert isinstance(comments, Ok)
    assert comments.value == ["primeiro update", "um aviso do fleet"]


@pytest.mark.asyncio
async def test_set_status_writes_status_column_with_mapped_label() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
    result = await provider.set_status(iid, StatusCanonico.IN_PROGRESS)
    assert isinstance(result, Ok)
    # escreveu a coluna de status com o rótulo-monday mapeado ("Working on it").
    assert (
        "change_simple_column_value",
        (BOARD, ITEM, "status", "Working on it"),
    ) in client.calls
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok) and got.value.status is StatusCanonico.IN_PROGRESS


@pytest.mark.asyncio
async def test_set_status_without_mapping_is_err() -> None:
    provider, _ = _provider()
    # WAITING não está no de/para padrão → erro de valor (não escreve às cegas).
    result = await provider.set_status(
        IssueId(Provider.MONDAY, BOARD, ITEM), StatusCanonico.WAITING
    )
    assert isinstance(result, Err) and result.error.kind == "invalid_signature"


@pytest.mark.asyncio
async def test_set_issue_state_closed_sets_done_status() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
    result = await provider.set_issue_state(iid, "closed")
    assert isinstance(result, Ok)
    got = await provider.get_issue(iid)
    assert isinstance(got, Ok)
    assert got.value.status is StatusCanonico.DONE
    assert got.value.state == "closed"


@pytest.mark.asyncio
async def test_native_issue_links_maps_subitem_and_dependency() -> None:
    provider, _ = _provider()
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
    result = await provider.native_issue_links(BOARD, [iid])
    assert isinstance(result, Ok)
    links = result.value
    # subitem 2001 → aresta épica pai(1001)→filho(2001).
    assert (iid, IssueId(Provider.MONDAY, BOARD, "2001"), "epic") in links
    # dependência 1002 → aresta depends-on do bloqueador(1002) para o dependente(1001).
    assert (IssueId(Provider.MONDAY, BOARD, "1002"), iid, "depends-on") in links


@pytest.mark.asyncio
async def test_native_issue_links_degrades_when_no_links() -> None:
    provider, client = _provider()
    client.item["subitems"] = []
    for col in client.item["column_values"]:
        if col["id"] == "deps":
            col["value"] = ""
    result = await provider.native_issue_links(BOARD, [IssueId(Provider.MONDAY, BOARD, ITEM)])
    assert isinstance(result, Ok) and result.value == []


@pytest.mark.asyncio
async def test_add_assignee_sets_people_column() -> None:
    provider, client = _provider()
    iid = IssueId(Provider.MONDAY, BOARD, ITEM)
    result = await provider.add_assignee(iid, "48202303")
    assert isinstance(result, Ok)
    kind, args = client.calls[-1]
    assert kind == "change_column_value"
    board, item_id, column_id, value = args
    assert board == BOARD and item_id == ITEM and column_id == "person"
    assert value == {"personsAndTeams": [{"id": 48202303, "kind": "person"}]}


@pytest.mark.asyncio
async def test_add_assignee_non_numeric_is_err() -> None:
    provider, _ = _provider()
    result = await provider.add_assignee(IssueId(Provider.MONDAY, BOARD, ITEM), "fulano")
    assert isinstance(result, Err) and result.error.kind == "invalid_signature"


@pytest.mark.asyncio
async def test_custom_status_map_and_columns_override_default() -> None:
    client = FakeMondayClient()
    # board que usa coluna "estado" em português e uma coluna de corpo custom.
    client.item["column_values"] = [
        {"id": "estado", "type": "status", "text": "Em andamento", "value": ""},
        {"id": "descricao", "type": "long_text", "text": "corpo custom", "value": ""},
    ]
    provider = MondayIssueProvider(
        client,
        status_column_id="estado",
        body_column_id="descricao",
        status_map={"Em andamento": StatusCanonico.IN_PROGRESS},
    )
    got = await provider.get_issue(IssueId(Provider.MONDAY, BOARD, ITEM))
    assert isinstance(got, Ok)
    assert got.value.status is StatusCanonico.IN_PROGRESS
    assert got.value.body == "corpo custom"


@pytest.mark.asyncio
async def test_get_issue_missing_item_is_err() -> None:
    provider, _ = _provider()
    result = await provider.get_issue(IssueId(Provider.MONDAY, BOARD, "404"))
    assert isinstance(result, Err) and result.error.kind == "effect"
