"""P6 (#452) — ``TrelloHttpClient`` (client HTTP real) via ``httpx.MockTransport``.

Exercita o caminho REST concreto do Trello SEM rede e SEM credencial: um ``MockTransport`` responde
canned e o handler confere método + URL + que ``key``/``token`` viajam em QUERY PARAMS em toda
chamada. Cobre leitura (get_card), listas (list_cards devolve array), criação (devolve o card),
update/comment/label/member (``Ok(None)``), ``list_recent_comments`` (achata ``data.card.idShort``
→ ``card_idShort``) e um erro HTTP (404 → ``Err`` do domínio ``trello``).
"""

from __future__ import annotations

import httpx

from roboto.issues.trello_provider import TrelloHttpClient
from roboto.result import Err, Ok

KEY = "trello-key"
TOKEN = "trello-tok"


def _assert_auth(request: httpx.Request) -> None:
    assert request.url.params["key"] == KEY
    assert request.url.params["token"] == TOKEN


async def test_get_card_parses_json_and_sends_key_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/1/cards/abc123"
        _assert_auth(request)
        return httpx.Response(200, json={"id": "card1", "shortLink": "abc123", "name": "Card"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.get_card("abc123")
        assert isinstance(result, Ok)
        assert result.value["shortLink"] == "abc123"
    finally:
        await http.aclose()


async def test_list_cards_returns_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/boards/b1/cards"
        _assert_auth(request)
        return httpx.Response(200, json=[{"id": "card1"}, {"id": "card2"}])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.list_cards("b1")
        assert isinstance(result, Ok)
        assert [c["id"] for c in result.value] == ["card1", "card2"]
    finally:
        await http.aclose()


async def test_create_card_returns_card_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/1/cards"
        assert request.url.params["idList"] == "l_backlog"
        assert request.url.params["name"] == "Novo"
        return httpx.Response(200, json={"id": "card2", "shortLink": "new2", "name": "Novo"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.create_card("l_backlog", "Novo", "desc")
        assert isinstance(result, Ok)
        assert result.value["shortLink"] == "new2"
    finally:
        await http.aclose()


async def test_update_card_serializes_bool_and_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/1/cards/abc123"
        assert request.url.params["closed"] == "true"  # bool → "true"/"false"
        return httpx.Response(200, json={"id": "card1"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.update_card("abc123", {"closed": True})
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_get_board_lists_returns_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/boards/b1/lists"
        return httpx.Response(200, json=[{"id": "l_todo", "name": "To Do"}])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.get_board_lists("b1")
        assert isinstance(result, Ok)
        assert result.value[0]["name"] == "To Do"
    finally:
        await http.aclose()


async def test_add_comment_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/1/cards/abc123/actions/comments"
        assert request.url.params["text"] == "oi"
        return httpx.Response(200, json={"id": "act1"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.add_comment("abc123", "oi")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_get_comments_filters_comment_card() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/cards/abc123/actions"
        assert request.url.params["filter"] == "commentCard"
        return httpx.Response(200, json=[{"id": "act1", "data": {"text": "oi"}}])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.get_comments("abc123")
        assert isinstance(result, Ok)
        assert result.value[0]["data"]["text"] == "oi"
    finally:
        await http.aclose()


async def test_add_label_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/1/cards/abc123/idLabels"
        assert request.url.params["value"] == "lbl_x"
        return httpx.Response(200, json=["lbl_x"])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.add_label("abc123", "lbl_x")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_remove_label_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/1/cards/abc123/idLabels/lbl_x"
        return httpx.Response(200, json={"_value": None})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.remove_label("abc123", "lbl_x")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_get_board_labels_returns_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/boards/b1/labels"
        return httpx.Response(200, json=[{"id": "lbl_backend", "name": "backend"}])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.get_board_labels("b1")
        assert isinstance(result, Ok)
        assert result.value[0]["name"] == "backend"
    finally:
        await http.aclose()


async def test_add_member_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/1/cards/abc123/idMembers"
        assert request.url.params["value"] == "user42"
        return httpx.Response(200, json=["user42"])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.add_member("abc123", "user42")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_list_recent_comments_flattens_card_idshort() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/1/boards/b1/actions"
        assert request.url.params["filter"] == "commentCard"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "aa11bb22cc33dd44ee5500ff",
                    "data": {"text": "oi", "card": {"idShort": 7}},
                }
            ],
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.list_recent_comments("b1")
        assert isinstance(result, Ok)
        action = result.value[0]
        assert action["card_idShort"] == 7  # achatado de data.card.idShort
        assert action["data"]["text"] == "oi"
    finally:
        await http.aclose()


async def test_http_error_is_err_with_trello_domain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="card not found")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        trello = TrelloHttpClient(KEY, TOKEN, client=http)
        result = await trello.get_card("zzz")
        assert isinstance(result, Err)
        assert result.error.kind == "trello"
    finally:
        await http.aclose()
