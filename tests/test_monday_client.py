"""P5 (#451) — ``MondayHttpClient`` (client HTTP real) via ``httpx.MockTransport``.

Exercita o caminho GraphQL concreto do monday SEM rede e SEM credencial: um ``MockTransport``
responde canned e o handler confere o endpoint único, o header ``Authorization`` (token sem
``Bearer``) e que o corpo carrega um ``query``. Cobre leitura (get_item extrai ``items[0]``),
items_page (extrai ``boards[].items_page.items``), criação (devolve o item), mutations
(``Ok(None)``), updates recentes (carimba ``item_id``) e dois caminhos de falha: erro HTTP e GraphQL
(a monday responde 200 com ``errors``).
"""

from __future__ import annotations

import json

import httpx

from roboto.issues.monday_provider import MondayHttpClient
from roboto.result import Err, Ok

TOKEN = "monday-tok"


async def test_get_item_extracts_first_item_and_sends_auth() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.monday.com"
        assert request.headers["Authorization"] == TOKEN  # sem "Bearer"
        body = json.loads(request.content)
        assert "query" in body and "items" in body["query"]
        return httpx.Response(
            200, json={"data": {"items": [{"id": "1001", "name": "Item"}]}}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.get_item("1001")
        assert isinstance(result, Ok)
        assert result.value is not None and result.value["id"] == "1001"
    finally:
        await http.aclose()


async def test_get_item_missing_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"items": []}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.get_item("404")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_items_page_extracts_items() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": {"boards": [{"items_page": {"cursor": None, "items": [{"id": "1"}]}}]}},
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.items_page("123", 25, None)
        assert isinstance(result, Ok)
        assert result.value[0]["id"] == "1"
    finally:
        await http.aclose()


async def test_create_item_returns_item() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "create_item" in body["query"]
        return httpx.Response(200, json={"data": {"create_item": {"id": "2002", "name": "Nova"}}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.create_item("123", "Nova", {"long_text": "corpo"})
        assert isinstance(result, Ok)
        assert result.value["id"] == "2002"
    finally:
        await http.aclose()


async def test_change_simple_column_value_is_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "change_simple_column_value" in body["query"]
        return httpx.Response(200, json={"data": {"change_simple_column_value": {"id": "1001"}}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.change_simple_column_value("123", "1001", "status", "Done")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_change_column_value_serializes_json_value() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        # valor TIPADO vai como string JSON na variável ``val``.
        esperado = json.dumps({"personsAndTeams": [{"id": 7, "kind": "person"}]})
        assert body["variables"]["val"] == esperado
        return httpx.Response(200, json={"data": {"change_column_value": {"id": "1001"}}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.change_column_value(
            "123", "1001", "person", {"personsAndTeams": [{"id": 7, "kind": "person"}]}
        )
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_create_update_returns_update() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"create_update": {"id": "9002", "body": "oi"}}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.create_update("1001", "oi")
        assert isinstance(result, Ok)
        assert result.value["id"] == "9002"
    finally:
        await http.aclose()


async def test_list_recent_updates_tags_item_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "boards": [
                        {
                            "items_page": {
                                "items": [
                                    {
                                        "id": "1001",
                                        "updates": [
                                            {"id": "9001", "body": "x", "text_body": "txt"}
                                        ],
                                    }
                                ]
                            }
                        }
                    ]
                }
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.list_recent_updates("123")
        assert isinstance(result, Ok)
        upd = result.value[0]
        assert upd["id"] == "9001" and upd["item_id"] == "1001"  # ``item_id`` carimbado
        assert upd["text_body"] == "txt"
    finally:
        await http.aclose()


async def test_graphql_errors_in_body_is_err() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # a monday responde 200 mesmo com erro de GraphQL → tem que virar Err.
        return httpx.Response(200, json={"errors": [{"message": "campo inválido"}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.get_item("1001")
        assert isinstance(result, Err)
        assert result.error.kind == "monday"
    finally:
        await http.aclose()


async def test_http_error_is_err_with_monday_domain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http)
        result = await monday.items_page("123", 25, None)
        assert isinstance(result, Err)
        assert result.error.kind == "monday"
    finally:
        await http.aclose()


# --- RNF7: paginação por cursor (next_items_page) + backoff/retry (sleep no-op) -------------------
async def _nosleep(_: float) -> None:
    """Sleep injetável no-op — garante que os testes de retry não durmam de verdade."""


async def test_items_page_follows_cursor() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        if calls["n"] == 1:
            assert "items_page" in body["query"]  # 1ª página via items_page
            return httpx.Response(
                200,
                json={
                    "data": {
                        "boards": [{"items_page": {"cursor": "CUR2", "items": [{"id": "1"}]}}]
                    }
                },
            )
        # 2ª página via next_items_page carregando o cursor
        assert "next_items_page" in body["query"]
        assert body["variables"]["cursor"] == "CUR2"
        return httpx.Response(
            200, json={"data": {"next_items_page": {"cursor": None, "items": [{"id": "2"}]}}}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http, sleep=_nosleep)
        result = await monday.items_page("123", 100, None)
        assert isinstance(result, Ok)
        assert [i["id"] for i in result.value] == ["1", "2"]  # as duas páginas concatenadas
        assert calls["n"] == 2
    finally:
        await http.aclose()


async def test_items_page_retries_on_429_with_retry_after_zero() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, text="rate limit")
        return httpx.Response(
            200,
            json={"data": {"boards": [{"items_page": {"cursor": None, "items": [{"id": "9"}]}}]}},
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http, sleep=_nosleep)
        result = await monday.items_page("123", 25, None)
        assert isinstance(result, Ok)
        assert result.value[0]["id"] == "9"
        assert calls["n"] == 2  # retry após 429 honrando Retry-After: 0
    finally:
        await http.aclose()


async def test_items_page_gives_up_after_bounded_attempts() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="boom")  # sempre 5xx transitório

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        monday = MondayHttpClient(TOKEN, client=http, sleep=_nosleep)
        result = await monday.items_page("123", 25, None)
        assert isinstance(result, Err)
        assert result.error.kind == "monday"
        assert calls["n"] == 4  # 1 original + 3 retries, então desiste
    finally:
        await http.aclose()
