"""``MondayIssueProvider`` — ``IssueProvider`` sobre o monday.com (Trilha P, P5 #451).

O monday.com NÃO tem pull-requests próprios (PR/CI são do code forge, §8.7), então este adapter
implementa SÓ o ``IssueProvider`` — nunca o ``PullRequestProvider``. Ele traduz, por código
determinístico (nunca LLM), o modelo do monday (um **item** numa **board**, colunas tipadas,
``updates``) para/deste modelo **canônico** (``Issue``/``IssueId``/``StatusCanonico``), do mesmo
jeito que o ``JiraIssueProvider`` traduz o Jira e o ``GithubIssueProvider`` traduz o GitHub.

Identidade (§5): o monday é **orientado a board/coluna** — uma "issue" é um **item** numa board.
``workspace`` é o **id da board** e a chave canônica é
``IssueId(Provider.MONDAY, board_id, item_id)`` → string ``monday:<board>/<item>`` (separador ``/``,
pois há workspace e o provedor não é de chave ``#N``). Onde a porta pede ``int``
(``list_open_issues``/``list_recent_comments``) usamos o id numérico do item/update.

Mapeamento do modelo (§4.2/§5), tudo CONFIG-driven (nada cravado):
- **corpo** (``body``) ↔ uma coluna long-text configurável (``body_column_id``, default
  ``"long_text"``). Escolha deliberada: assim ``comment``/``get_comments`` podem mapear para os
  **updates** do item (a trilha de comentários do monday) sem conflitar com o corpo.
- **status** ↔ uma coluna de status (``status_column_id``, default ``"status"``) + um de/para
  ``rótulo-monday ↔ StatusCanonico`` INJETADO (``status_map``). ``set_status`` escreve a coluna via
  ``change_simple_column_value``; ``get_issue.status`` lê o ``text`` da coluna pelo de/para
  (fallback BACKLOG).
- **labels** ↔ uma coluna de tags/labels (``labels_column_id``, default ``"tags"``), lidas/escritas
  como texto separado por vírgula (``change_simple_column_value``).
- **assignee** ↔ uma coluna de pessoas (``people_column_id``, default ``"person"``);
  ``add_assignee`` seta via ``change_column_value`` com o JSON ``personsAndTeams``.
- **state**: ``closed`` se o status mapear para ``DONE``, senão ``open``; ``set_issue_state`` com
  ``closed`` escreve o rótulo-monday de ``DONE`` na coluna de status (sem arquivar — documentado).
- **links nativos**: subitem → ``epic`` (pai→filho), coluna de dependência → ``depends-on``. O grafo
  do monday é **config-dependente**; degrada gracioso → ``Ok([])`` quando as colunas não existem.

Modelado a partir da monday GraphQL API (endpoint único ``https://api.monday.com/v2``, header
``Authorization: <token>`` + ``API-Version``), docs ``developer.monday.com/api-reference``:
- listar itens de uma board: ``boards(ids:[board]){items_page(limit, query_params){cursor items{
  id name column_values{id text value} }}}``;
- obter item: ``items(ids:[item]){id name column_values{id text value} subitems{id} updates{id}}``;
- criar item: mutation ``create_item(board_id, item_name, column_values){id name}``;
- escrever coluna: ``change_simple_column_value(board_id,item_id,column_id,value)`` /
  ``change_column_value(... value:JSON)``;
- updates (comentários): mutation ``create_update(item_id, body){id body}`` e query
  ``items(ids){updates{id body text_body}}``.
Auth (token/header) vive no client HTTP concreto, NÃO aqui; nenhum segredo neste módulo.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol

from roboto.issues.port import (
    Issue,
    IssueId,
    IssueLink,
    IssueRef,
    Provider,
    StatusCanonico,
)
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# JSON cru do monday é uma árvore livre; tipamos como Mapping/Any no limite do client.
MondayJson = Mapping[str, Any]

# de/para padrão rótulo-de-status-monday → StatusCanonico (§4.2). SOBRESCRITÍVEL por board via
# ``status_map`` no construtor; este é só um default sensato para uma board comum.
DEFAULT_STATUS_MAP: dict[str, StatusCanonico] = {
    "Backlog": StatusCanonico.BACKLOG,
    "To Do": StatusCanonico.TO_DO,
    "Working on it": StatusCanonico.IN_PROGRESS,
    "In Review": StatusCanonico.IN_REVIEW,
    "Blocked": StatusCanonico.BLOCKED,
    "Done": StatusCanonico.DONE,
}


class MondayClient(Protocol):
    """Só os métodos da monday GraphQL API que o adapter consome (Protocol ESTRUTURAL) — mantém o
    adapter desacoplado do client HTTP concreto (httpx/GraphQL) e testável com um fake. Cada método
    devolve ``Result`` com o JSON cru do monday (ou ``None`` quando a mutation não retorna dado)."""

    async def items_page(
        self, board_id: str, limit: int, query_params: MondayJson | None
    ) -> Result[list[MondayJson], Error]:
        """``boards(ids:[board]){items_page(limit, query_params){items{id name column_values}}}`` →
        lista de itens (``id``/``name``/``column_values`` em cada)."""
        ...

    async def get_item(self, item_id: str) -> Result[MondayJson | None, Error]:
        """``items(ids:[item]){id name column_values subitems updates}`` → o item (ou ``None``)."""
        ...

    async def create_item(
        self, board_id: str, name: str, column_values: MondayJson
    ) -> Result[MondayJson, Error]:
        """Mutation ``create_item(board_id,item_name,column_values){id name}`` → o item criado."""
        ...

    async def change_simple_column_value(
        self, board_id: str, item_id: str, column_id: str, value: str
    ) -> Result[None, Error]:
        """Mutation ``change_simple_column_value`` — escreve um valor SIMPLES (string) na coluna."""
        ...

    async def change_column_value(
        self, board_id: str, item_id: str, column_id: str, value: MondayJson
    ) -> Result[None, Error]:
        """Mutation ``change_column_value`` — escreve um valor JSON TIPADO (people/tags/etc.)."""
        ...

    async def create_update(self, item_id: str, body: str) -> Result[MondayJson, Error]:
        """Mutation ``create_update(item_id,body){id body}`` → o update criado (comentário)."""
        ...

    async def get_updates(self, item_id: str) -> Result[list[MondayJson], Error]:
        """``items(ids){updates{id body text_body}}`` → os updates (comentários) do item."""
        ...

    async def list_recent_updates(self, board_id: str) -> Result[list[MondayJson], Error]:
        """Updates recentes da board (``id``, ``item_id``, ``text_body``) — alimenta o laço do
        gatilho por comentário (#166). A implementação concreta decide a janela/ordenação."""
        ...


# --- helpers de tradução monday → canônico --------------------------------------------------------
def _column_text(columns: Sequence[MondayJson], column_id: str) -> str:
    """Texto (``text``) da coluna ``column_id`` dentro de ``column_values`` (vazio se ausente)."""
    for col in columns:
        if isinstance(col, Mapping) and str(col.get("id", "")) == column_id:
            return str(col.get("text") or "")
    return ""


def _parse_labels(raw: str) -> list[str]:
    """Texto de uma coluna de tags/labels (CSV do monday) → lista de labels (sem vazios)."""
    return [part.strip() for part in raw.split(",") if part.strip()]


def _int_or_zero(raw: object) -> int:
    """Converte para ``int`` degradando gracioso (id ausente/não-numérico vira ``0``)."""
    text = str(raw or "").strip()
    return int(text) if text.isdigit() else 0


class MondayIssueProvider:
    """Implementa ``IssueProvider`` sobre o monday.com (P5 #451). ``workspace`` é o **id da board**.
    Tipado contra o Protocol estrutural ``MondayClient`` (desacoplado do httpx). Todo o mapeamento
    de colunas (status/labels/people/body) é injetado no construtor — nada cravado (§4.2)."""

    def __init__(
        self,
        client: MondayClient,
        *,
        status_column_id: str = "status",
        labels_column_id: str = "tags",
        people_column_id: str = "person",
        body_column_id: str = "long_text",
        status_map: Mapping[str, StatusCanonico] | None = None,
    ) -> None:
        self._client = client
        self._status_column_id = status_column_id
        self._labels_column_id = labels_column_id
        self._people_column_id = people_column_id
        self._body_column_id = body_column_id
        # de/para rótulo-monday → canônico (§4.2); e o reverso canônico → rótulo-monday p/ escrever.
        self._status_map: dict[str, StatusCanonico] = dict(status_map or DEFAULT_STATUS_MAP)
        self._reverse_map: dict[StatusCanonico, str] = {}
        for label, canonico in self._status_map.items():
            self._reverse_map.setdefault(canonico, label)

    @property
    def provider(self) -> str:
        return Provider.MONDAY

    # --- tradução monday → canônico ---------------------------------------------------------------
    def _status_from_label(self, label: str) -> StatusCanonico:
        """Rótulo da coluna de status → ``StatusCanonico`` pelo de/para injetado (senão BACKLOG)."""
        return self._status_map.get(label, StatusCanonico.BACKLOG)

    def _to_issue(self, board_id: str, raw: MondayJson) -> Issue:
        item_id = str(raw.get("id", ""))
        columns = list(raw.get("column_values") or [])
        status_label = _column_text(columns, self._status_column_id)
        status = self._status_from_label(status_label)
        assignee = _column_text(columns, self._people_column_id)
        return Issue(
            id=IssueId(Provider.MONDAY, board_id, item_id),
            title=str(raw.get("name", "")),
            body=_column_text(columns, self._body_column_id),
            state="closed" if status is StatusCanonico.DONE else "open",
            status=status,
            labels=_parse_labels(_column_text(columns, self._labels_column_id)),
            assignees=[assignee] if assignee else [],
            url="",
        )

    # --- leitura ----------------------------------------------------------------------------------
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        result = await self._client.items_page(workspace, limit, None)
        if isinstance(result, Err):
            return result
        issues = [
            self._to_issue(workspace, raw)
            for raw in result.value
            if isinstance(raw, Mapping)
        ]
        # "aberta" no canônico: status != DONE (coerente com ``state``).
        return Ok([issue for issue in issues if issue.state == "open"])

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        """Lista leve ``(nº, título)``. O ``int`` é o id numérico do item do monday."""
        result = await self._client.items_page(workspace, limit, None)
        if isinstance(result, Err):
            return result
        rows: list[tuple[int, str]] = []
        for raw in result.value:
            if not isinstance(raw, Mapping):
                continue
            if self._to_issue(workspace, raw).state != "open":
                continue
            rows.append((_int_or_zero(raw.get("id")), str(raw.get("name", ""))))
        return Ok(rows)

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """``(update_id, item_id, body)``. ``update_id``/``item_id`` são os ids numéricos do monday;
        ``body`` é o texto plano do update (``text_body``, com fallback para ``body``)."""
        result = await self._client.list_recent_updates(workspace)
        if isinstance(result, Err):
            return result
        rows: list[tuple[int, int, str]] = []
        for raw in result.value:
            if not isinstance(raw, Mapping):
                continue
            body = str(raw.get("text_body") or raw.get("body") or "")
            rows.append((_int_or_zero(raw.get("id")), _int_or_zero(raw.get("item_id")), body))
        return Ok(rows)

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        """Arestas nativas a partir de subitems (pai→filho, ``epic``) e da coluna de dependência
        (``depends-on``). Best-effort e CONFIG-dependente: degrada gracioso (``Ok([])``) quando o
        item não tem subitems nem a coluna de dependência configurada."""
        links: list[IssueLink] = []
        for issue_id in ids:
            result = await self._client.get_item(issue_id.key)
            if isinstance(result, Err):
                return result
            raw = result.value
            if not isinstance(raw, Mapping):
                continue
            parent = IssueId(Provider.MONDAY, issue_id.workspace, issue_id.key)
            # subitem → aresta épica pai→filho (o item consultado é o pai).
            for sub in raw.get("subitems") or []:
                if not isinstance(sub, Mapping):
                    continue
                sub_id = str(sub.get("id", ""))
                if sub_id:
                    child = IssueId(Provider.MONDAY, issue_id.workspace, sub_id)
                    links.append((parent, child, "epic"))
            # coluna de dependência (board_relation/dependency) → cada dependência é um bloqueador.
            for dep_id in self._dependency_ids(raw.get("column_values") or []):
                blocker = IssueId(Provider.MONDAY, issue_id.workspace, dep_id)
                links.append((blocker, parent, "depends-on"))
        return Ok(links)

    def _dependency_ids(self, columns: Sequence[MondayJson]) -> list[str]:
        """Ids de itens linkados numa coluna de dependência (``dependency``/``board_relation``). O
        ``value`` dessas colunas é um JSON ``{"linkedPulseIds":[{"linkedPulseId":123}]}``. Degrada
        gracioso: coluna ausente/sem valor → lista vazia."""
        ids: list[str] = []
        for col in columns:
            if not isinstance(col, Mapping):
                continue
            col_type = str(col.get("type", ""))
            if col_type not in ("dependency", "board_relation"):
                continue
            raw_value = col.get("value")
            if not raw_value:
                continue
            try:
                parsed = json.loads(raw_value) if isinstance(raw_value, str) else raw_value
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed, Mapping):
                continue
            for linked in parsed.get("linkedPulseIds") or []:
                if isinstance(linked, Mapping) and linked.get("linkedPulseId") is not None:
                    ids.append(str(linked["linkedPulseId"]))
        return ids

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        result = await self._client.get_item(id.key)
        if isinstance(result, Err):
            return result
        raw = result.value
        if not isinstance(raw, Mapping):
            return Err(Error(kind="effect", message=f"item não encontrado: {id.canonical()}"))
        return Ok(self._to_issue(id.workspace, raw))

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        """``closed`` se o status da coluna mapeia para ``DONE``, senão ``open``."""
        result = await self.get_issue(id)
        if isinstance(result, Err):
            return result
        return Ok(result.value.state)

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        result = await self.get_issue(id)
        if isinstance(result, Err):
            return result
        return Ok(result.value.labels)

    # --- mutação ----------------------------------------------------------------------------------
    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        """Cria um item na board ``workspace``, já com o corpo na coluna long-text configurada."""
        column_values: dict[str, Any] = {self._body_column_id: body}
        result = await self._client.create_item(workspace, title, column_values)
        if isinstance(result, Err):
            return result
        item_id = str(result.value.get("id", ""))
        return Ok(IssueRef(id=IssueId(Provider.MONDAY, workspace, item_id)))

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        """Atualiza nome e corpo. ``name`` é uma coluna especial do monday; aqui escrevemos o corpo
        na coluna long-text e o título via a coluna especial ``name`` (ambas simples)."""
        name_result = await self._client.change_simple_column_value(
            id.workspace, id.key, "name", title
        )
        if isinstance(name_result, Err):
            return name_result
        return await self._client.change_simple_column_value(
            id.workspace, id.key, self._body_column_id, body
        )

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        """``closed`` escreve o rótulo-monday de ``DONE`` na coluna de status; ``open`` escreve o de
        ``TO_DO`` (ou ``BACKLOG`` se não houver). Sem arquivar — decisão documentada (§5)."""
        target = StatusCanonico.DONE if state.strip().lower() == "closed" else StatusCanonico.TO_DO
        if target is StatusCanonico.TO_DO and target not in self._reverse_map:
            target = StatusCanonico.BACKLOG
        return await self.set_status(id, target)

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        """Projeta ``StatusCanonico`` na coluna de status: resolve o rótulo-monday (de/para) e grava
        via ``change_simple_column_value`` (§4.2). Sem mapeamento → erro (não escreve às cegas)."""
        label = self._reverse_map.get(status)
        if label is None:
            return Err(Error(kind="invalid_signature", message=f"status sem mapeamento: {status}"))
        return await self._client.change_simple_column_value(
            id.workspace, id.key, self._status_column_id, label
        )

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        """Adiciona um label à coluna de tags (CSV): lê os atuais, acrescenta e regrava."""
        current = await self.get_issue_labels(id)
        if isinstance(current, Err):
            return current
        labels = list(current.value)
        if label not in labels:
            labels.append(label)
        return await self._client.change_simple_column_value(
            id.workspace, id.key, self._labels_column_id, ", ".join(labels)
        )

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        current = await self.get_issue_labels(id)
        if isinstance(current, Err):
            return current
        labels = [existing for existing in current.value if existing != label]
        return await self._client.change_simple_column_value(
            id.workspace, id.key, self._labels_column_id, ", ".join(labels)
        )

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        """Seta a coluna de pessoas com o id numérico do usuário no JSON ``personsAndTeams`` do
        monday. ``login`` não-numérico degrada gracioso (erro de valor, não escreve às cegas)."""
        person_id = _int_or_zero(login)
        if person_id == 0:
            return Err(Error(kind="invalid_signature", message=f"assignee inválido: {login}"))
        value = {"personsAndTeams": [{"id": person_id, "kind": "person"}]}
        return await self._client.change_column_value(
            id.workspace, id.key, self._people_column_id, value
        )

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        """Posta um comentário como **update** do item (a trilha nativa do monday)."""
        result = await self._client.create_update(id.key, body)
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        """Corpos dos **updates** do item (texto plano ``text_body``, fallback ``body``)."""
        result = await self._client.get_updates(id.key)
        if isinstance(result, Err):
            return result
        return Ok([str(u.get("text_body") or u.get("body") or "") for u in result.value])


# --- client HTTP REAL (httpx/GraphQL) -------------------------------------------------------------
# ``MondayHttpClient`` satisfaz o Protocol ``MondayClient`` falando com a monday GraphQL API via
# httpx. Endpoint ÚNICO ``https://api.monday.com/v2``; cada método é uma query/mutation GraphQL
# montada e enviada por ``_gql``. Auth é o token no header ``Authorization`` (SEM ``Bearer`` — a
# monday usa formato não-padrão). O caminho REST NÃO é exercitado no CI com credencial real — é
# testado via ``httpx.MockTransport`` injetando respostas canônicas (ver
# ``tests/test_monday_client.py``). Erros são VALORES: capturamos ``httpx.HTTPError`` e também os
# ``errors`` do corpo GraphQL, devolvendo ``Err(Error("monday", ...))``.

import httpx  # noqa: E402  (import tardio: mantém o adapter puro no topo do módulo)

from roboto.issues._http import request_with_retry  # noqa: E402

_LOG = logging.getLogger(__name__)

_ENDPOINT = "https://api.monday.com/v2"

# teto DURO de páginas que ``items_page`` segue por ``cursor`` (anti-loop). Ao bater nele com cursor
# ainda presente, logamos um aviso (RNF7: nunca truncar em silêncio além da primeira página).
_MONDAY_MAX_PAGES = 20

# janela FIXA de ``list_recent_updates``: lê os 25 itens mais recentes da board e seus updates. É
# deliberadamente uma janela (não paginação completa): o gatilho por comentário (#166) só precisa
# dos updates RECENTES; varrer a board inteira seria caro e desnecessário. Documentado no método.
_MONDAY_UPDATES_WINDOW = 25


class MondayHttpClient:
    """Client HTTP concreto do monday.com (satisfaz ``MondayClient``). Auth por token no header
    ``Authorization`` (sem ``Bearer``) + ``API-Version``. ``client`` injetável para teste (reusa);
    sem ele, abre e fecha um ``httpx.AsyncClient`` por chamada (padrão ``owns``)."""

    def __init__(
        self,
        api_token: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        api_version: str = "2024-10",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._token = api_token
        self._client = client
        self._timeout = timeout
        self._api_version = api_version
        self._sleep = sleep

    async def _gql(self, query: str, variables: MondayJson) -> Result[MondayJson, Error]:
        """POSTa uma operação GraphQL e devolve o ``data`` (ou ``Err`` se houver erro HTTP OU
        ``errors`` no corpo — a monday responde 200 mesmo com erro de GraphQL)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    _ENDPOINT,
                    headers={
                        "Authorization": self._token,
                        "API-Version": self._api_version,
                        "Content-Type": "application/json",
                    },
                    json={"query": query, "variables": dict(variables)},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("errors"):  # GraphQL devolve 200 com ``errors`` → é falha
                return Err(Error("monday", f"graphql: {payload['errors']}"))
            data = payload.get("data")
            return Ok(data if isinstance(data, Mapping) else {})
        except httpx.HTTPStatusError as exc:
            detalhe = (exc.response.text or "")[:300]
            return Err(Error("monday", f"gql: {exc.response.status_code} {detalhe}"))
        except httpx.HTTPError as exc:
            return Err(Error("monday", f"gql: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def items_page(
        self, board_id: str, limit: int, query_params: MondayJson | None
    ) -> Result[list[MondayJson], Error]:
        """``boards(ids){items_page(limit){cursor items}}`` com PAGINAÇÃO por ``cursor`` (RNF7):
        após a primeira página, segue com ``next_items_page(limit, cursor)`` até o cursor ser nulo,
        bater o ``limit`` pedido ou o teto duro de páginas (``_MONDAY_MAX_PAGES``). Mantém o SHAPE
        que o adapter consome (a lista de itens). Se truncar no teto com cursor, loga um aviso."""
        query = (
            "query($board:ID!,$limit:Int!){boards(ids:[$board]){"
            "items_page(limit:$limit){cursor items{id name "
            "column_values{id text value type}}}}}"
        )
        result = await self._gql(query, {"board": board_id, "limit": limit})
        if isinstance(result, Err):
            return result
        boards = result.value.get("boards") or []
        if not boards or not isinstance(boards[0], Mapping):
            return Ok([])
        page = boards[0].get("items_page") or {}
        items: list[MondayJson] = [
            raw for raw in (page.get("items") or []) if isinstance(raw, Mapping)
        ]
        cursor = page.get("cursor")
        pages = 1
        while cursor and len(items) < limit and pages < _MONDAY_MAX_PAGES:
            nxt = await self._next_items_page(str(cursor), limit)
            if isinstance(nxt, Err):
                return nxt
            next_page = nxt.value
            items.extend(
                raw for raw in (next_page.get("items") or []) if isinstance(raw, Mapping)
            )
            cursor = next_page.get("cursor")
            pages += 1
        if cursor and len(items) < limit:
            _LOG.warning(
                "items_page %s: teto de %d páginas atingido com %d itens; há MAIS (cursor)",
                board_id,
                _MONDAY_MAX_PAGES,
                len(items),
            )
        return Ok(items)

    async def _next_items_page(self, cursor: str, limit: int) -> Result[MondayJson, Error]:
        """``next_items_page(limit, cursor){cursor items}`` — segue a paginação do monday a partir
        de um ``cursor`` (privado; NÃO é método do Protocol). Devolve o page-object
        (``cursor``+``items``) ou ``Err`` em falha de transporte/GraphQL."""
        query = (
            "query($cursor:String!,$limit:Int!){next_items_page(limit:$limit,cursor:$cursor){"
            "cursor items{id name column_values{id text value type}}}}"
        )
        result = await self._gql(query, {"cursor": cursor, "limit": limit})
        if isinstance(result, Err):
            return result
        page = result.value.get("next_items_page")
        return Ok(page if isinstance(page, Mapping) else {})

    async def get_item(self, item_id: str) -> Result[MondayJson | None, Error]:
        query = (
            "query($item:[ID!]){items(ids:$item){id name "
            "column_values{id text value type} subitems{id name} "
            "updates{id body text_body}}}"
        )
        result = await self._gql(query, {"item": [item_id]})
        if isinstance(result, Err):
            return result
        items = result.value.get("items") or []
        if not items or not isinstance(items[0], Mapping):
            return Ok(None)
        return Ok(items[0])

    async def create_item(
        self, board_id: str, name: str, column_values: MondayJson
    ) -> Result[MondayJson, Error]:
        mutation = (
            "mutation($board:ID!,$name:String!,$cols:JSON){"
            "create_item(board_id:$board,item_name:$name,column_values:$cols){id name}}"
        )
        result = await self._gql(
            mutation,
            {"board": board_id, "name": name, "cols": json.dumps(dict(column_values))},
        )
        if isinstance(result, Err):
            return result
        item = result.value.get("create_item")
        return Ok(item if isinstance(item, Mapping) else {})

    async def change_simple_column_value(
        self, board_id: str, item_id: str, column_id: str, value: str
    ) -> Result[None, Error]:
        mutation = (
            "mutation($board:ID!,$item:ID!,$col:String!,$val:String!){"
            "change_simple_column_value(board_id:$board,item_id:$item,"
            "column_id:$col,value:$val){id}}"
        )
        result = await self._gql(
            mutation,
            {"board": board_id, "item": item_id, "col": column_id, "val": value},
        )
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def change_column_value(
        self, board_id: str, item_id: str, column_id: str, value: MondayJson
    ) -> Result[None, Error]:
        mutation = (
            "mutation($board:ID!,$item:ID!,$col:String!,$val:JSON!){"
            "change_column_value(board_id:$board,item_id:$item,"
            "column_id:$col,value:$val){id}}"
        )
        result = await self._gql(
            mutation,
            {
                "board": board_id,
                "item": item_id,
                "col": column_id,
                "val": json.dumps(dict(value)),  # valor TIPADO vai como string JSON
            },
        )
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def create_update(self, item_id: str, body: str) -> Result[MondayJson, Error]:
        mutation = (
            "mutation($item:ID!,$body:String!){"
            "create_update(item_id:$item,body:$body){id body}}"
        )
        result = await self._gql(mutation, {"item": item_id, "body": body})
        if isinstance(result, Err):
            return result
        update = result.value.get("create_update")
        return Ok(update if isinstance(update, Mapping) else {})

    async def get_updates(self, item_id: str) -> Result[list[MondayJson], Error]:
        query = "query($item:[ID!]){items(ids:$item){updates{id body text_body}}}"
        result = await self._gql(query, {"item": [item_id]})
        if isinstance(result, Err):
            return result
        items = result.value.get("items") or []
        if not items or not isinstance(items[0], Mapping):
            return Ok([])
        updates = items[0].get("updates") or []
        return Ok([raw for raw in updates if isinstance(raw, Mapping)])

    async def list_recent_updates(self, board_id: str) -> Result[list[MondayJson], Error]:
        """Updates recentes da board: lista os itens da board e, para cada update, devolve ``id``,
        ``item_id`` (carimbado) e ``text_body`` — a forma que o adapter consome. Usa uma JANELA FIXA
        dos ``_MONDAY_UPDATES_WINDOW`` itens mais recentes (não paginação completa): o gatilho por
        comentário (#166) só precisa dos updates RECENTES — varrer a board inteira seria caro e não
        traria valor. Retry de 429/5xx herdado do ``_gql``."""
        query = (
            "query($board:ID!,$limit:Int!){boards(ids:[$board]){items_page(limit:$limit){items{id "
            "updates{id body text_body}}}}}"
        )
        result = await self._gql(query, {"board": board_id, "limit": _MONDAY_UPDATES_WINDOW})
        if isinstance(result, Err):
            return result
        boards = result.value.get("boards") or []
        if not boards or not isinstance(boards[0], Mapping):
            return Ok([])
        page = boards[0].get("items_page") or {}
        out: list[MondayJson] = []
        for item in page.get("items") or []:
            if not isinstance(item, Mapping):
                continue
            item_id = str(item.get("id", ""))
            for upd in item.get("updates") or []:
                if not isinstance(upd, Mapping):
                    continue
                tagged = dict(upd)
                tagged["item_id"] = item_id  # o adapter lê ``item_id`` de cada update
                out.append(tagged)
        return Ok(out)
