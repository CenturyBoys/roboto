"""P4 (#450) — ``JiraHttpClient`` (client HTTP real) via ``httpx.MockTransport``.

Exercita o caminho REST concreto do Jira Cloud SEM rede e SEM credencial: um ``MockTransport``
responde canned e, de quebra, o handler confere método + URL + o header ``Authorization: Basic``
(auth HTTP Basic de e-mail + API token). Cobre leitura (get_issue), busca (extrai ``.issues``),
criação (devolve o ref JSON), transições/comentários/assignee (``Ok(None)``) e um erro HTTP
(404/500 → ``Err`` do domínio ``jira``).
"""

from __future__ import annotations

import base64

import httpx

from roboto.issues.jira_provider import JiraHttpClient
from roboto.result import Err, Ok

SITE = "https://x.atlassian.net"
EMAIL = "bot@acme.dev"
TOKEN = "api-tok"
_EXPECTED_BASIC = "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()


async def test_get_issue_parses_json_and_sends_basic_auth() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/rest/api/3/issue/PROJ-1"
        assert request.headers["Authorization"] == _EXPECTED_BASIC
        return httpx.Response(200, json={"key": "PROJ-1", "fields": {"summary": "Oi"}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.get_issue("PROJ-1")
        assert isinstance(result, Ok)
        assert result.value["key"] == "PROJ-1"
    finally:
        await http.aclose()


async def test_search_issues_extracts_issues_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/rest/api/3/search/jql"
        assert request.headers["Authorization"] == _EXPECTED_BASIC
        return httpx.Response(200, json={"issues": [{"key": "PROJ-1"}, {"key": "PROJ-2"}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.search_issues("PROJ", "project = PROJ", 50)
        assert isinstance(result, Ok)
        assert [i["key"] for i in result.value] == ["PROJ-1", "PROJ-2"]
    finally:
        await http.aclose()


async def test_create_issue_returns_ref_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/rest/api/3/issue"
        return httpx.Response(
            201, json={"id": "10002", "key": "PROJ-2", "self": f"{SITE}/.../PROJ-2"}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.create_issue("PROJ", {"fields": {"summary": "Nova"}})
        assert isinstance(result, Ok)
        assert result.value["key"] == "PROJ-2"
    finally:
        await http.aclose()


async def test_get_transitions_extracts_transitions_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rest/api/3/issue/PROJ-1/transitions"
        body = {"transitions": [{"id": "11", "to": {"name": "In Progress"}}]}
        return httpx.Response(200, json=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.get_transitions("PROJ-1")
        assert isinstance(result, Ok)
        assert result.value[0]["id"] == "11"
    finally:
        await http.aclose()


async def test_transition_issue_returns_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/rest/api/3/issue/PROJ-1/transitions"
        return httpx.Response(204)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.transition_issue("PROJ-1", "11")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_get_comments_extracts_comments_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rest/api/3/issue/PROJ-1/comment"
        return httpx.Response(200, json={"comments": [{"id": "9001", "body": {}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.get_comments("PROJ-1")
        assert isinstance(result, Ok)
        assert result.value[0]["id"] == "9001"
    finally:
        await http.aclose()


async def test_assign_returns_ok_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/rest/api/3/issue/PROJ-1/assignee"
        return httpx.Response(204)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.assign("PROJ-1", "557058:abc")
        assert isinstance(result, Ok) and result.value is None
    finally:
        await http.aclose()


async def test_list_recent_comments_aggregates_and_tags_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": [{"key": "PROJ-1"}]})
        assert request.url.path == "/rest/api/3/issue/PROJ-1/comment"
        return httpx.Response(200, json={"comments": [{"id": "9001", "body": {}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.list_recent_comments("PROJ")
        assert isinstance(result, Ok)
        assert result.value[0]["issueKey"] == "PROJ-1"  # carimbado p/ o adapter
        assert result.value[0]["id"] == "9001"
    finally:
        await http.aclose()


async def test_http_error_is_err_with_jira_domain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"errorMessages": ["não existe"]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        jira = JiraHttpClient(SITE, EMAIL, TOKEN, client=http)
        result = await jira.get_issue("PROJ-404")
        assert isinstance(result, Err)
        assert result.error.kind == "jira"
    finally:
        await http.aclose()
