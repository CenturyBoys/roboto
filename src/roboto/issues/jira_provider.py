"""``JiraIssueProvider`` — ``IssueProvider`` sobre o Jira Cloud (Trilha P, P4 #450).

O Jira NÃO tem pull-requests próprios (PR/CI são do code forge, §8.7), então este adapter implementa
SÓ o ``IssueProvider`` — nunca o ``PullRequestProvider``. Ele traduz, por código determinístico
(nunca LLM), o modelo do Jira (issue ``PROJ-123``, corpo em ADF, status de workflow) para/deste
modelo **canônico** (``Issue``/``IssueId``/``StatusCanonico``), do mesmo jeito que o
``GithubIssueProvider`` traduz o GitHub e o ``NativeIssueProvider`` traduz o store nativo.

Identidade (§5): ``workspace`` é a **chave do projeto** (ex.: ``PROJ``) e a chave canônica é
``IssueId(Provider.JIRA, "", "PROJ-123")`` → string ``jira:PROJ-123``. O Jira não tem o conceito de
``#N``; onde a porta pede ``int`` (``list_open_issues``/``list_recent_comments``) usamos a PARTE
NUMÉRICA da chave (``123`` de ``PROJ-123``) como número da issue — documentado em cada método.

Status (§4.2): o workflow do Jira é CONFIGURÁVEL por projeto, então o de/para
``nome-de-status-Jira ↔ StatusCanonico`` é um dict INJETADO (``status_map``), nunca cravado na
lógica. ``set_status`` resolve o nome-Jira alvo e executa uma TRANSIÇÃO de workflow (acha a
transição cujo status-destino bate e dá ``POST /transitions``) — não dá pra "setar status" direto.

Modelado a partir da Jira Cloud REST API v3 (``/rest/api/3/...``):
- buscar issues: ``POST /rest/api/3/search/jql`` ``{jql, maxResults, fields}`` → ``{issues:[...]}``;
- obter issue: ``GET /rest/api/3/issue/{key}`` (campos ``summary``/``description``(ADF)/``status``/
  ``labels``/``assignee``/``issuelinks``);
- criar: ``POST /rest/api/3/issue`` ``{fields: {project, summary, description, issuetype}}``;
- editar: ``PUT /rest/api/3/issue/{key}`` ``{fields: {...}}``;
- transições: ``GET /rest/api/3/issue/{key}/transitions`` → ``{transitions: [{id, to: {...}}]}`` e
  ``POST .../transitions`` ``{transition: {id}}``;
- comentários: ``POST /rest/api/3/issue/{key}/comment`` ``{body: <ADF>}`` e ``GET .../comment``;
- assignee: ``PUT /rest/api/3/issue/{key}/assignee`` ``{accountId}``.
Auth é Basic (e-mail + API token) por conta pessoal, ou Bearer (OAuth) por app — tratado no client
HTTP concreto, NÃO aqui; nenhum segredo vive neste módulo.
"""

from __future__ import annotations

import asyncio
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

# JSON cru do Jira é uma árvore livre; tipamos como Mapping/Any no limite do client.
JiraJson = Mapping[str, Any]

# de/para padrão nome-de-status-Jira → StatusCanonico (§4.2). SOBRESCRITÍVEL por projeto via
# ``status_map`` no construtor; este é só um default sensato para um workflow comum.
DEFAULT_STATUS_MAP: dict[str, StatusCanonico] = {
    "Backlog": StatusCanonico.BACKLOG,
    "To Do": StatusCanonico.TO_DO,
    "In Progress": StatusCanonico.IN_PROGRESS,
    "In Review": StatusCanonico.IN_REVIEW,
    "Blocked": StatusCanonico.BLOCKED,
    "Done": StatusCanonico.DONE,
}

# tipos de ligação do Jira → ``kind`` canônico da aresta (mesmo vocabulário de ``app/issue_graph``).
# "is blocked by" (inward de Blocks) é um bloqueador → ``depends-on``; Epic Link / parent → épico.
_BLOCKED_BY_NAMES = frozenset({"is blocked by"})
_EPIC_NAMES = frozenset({"epic", "parent", "is child of", "is parent of"})

# JQL que lista as issues ABERTAS do projeto (categoria de status != Done), mais recentes primeiro.
_JQL_OPEN = 'project = "{project}" AND statusCategory != Done ORDER BY updated DESC'


class JiraClient(Protocol):
    """Só os métodos da Jira Cloud REST API v3 que o adapter consome (Protocol ESTRUTURAL) — mantém
    o adapter desacoplado do client HTTP concreto (httpx) e testável com um fake. Cada método
    devolve ``Result`` com o JSON cru do Jira (ou ``None`` quando a API responde 204)."""

    async def search_issues(
        self, project: str, jql: str, limit: int
    ) -> Result[list[JiraJson], Error]:
        """``POST /rest/api/3/search/jql`` → lista de issues (``key``/``id``/``fields`` em cada)."""
        ...

    async def get_issue(self, key: str) -> Result[JiraJson, Error]:
        """``GET /rest/api/3/issue/{key}`` → a issue completa (com ``fields.issuelinks``)."""
        ...

    async def create_issue(self, project: str, fields: JiraJson) -> Result[JiraJson, Error]:
        """``POST /rest/api/3/issue`` → ``{id, key, self}`` da issue criada."""
        ...

    async def update_issue(self, key: str, fields: JiraJson) -> Result[None, Error]:
        """``PUT /rest/api/3/issue/{key}`` ``{fields}`` (204 No Content)."""
        ...

    async def get_transitions(self, key: str) -> Result[list[JiraJson], Error]:
        """``GET /rest/api/3/issue/{key}/transitions`` → transições válidas do status atual."""
        ...

    async def transition_issue(self, key: str, transition_id: str) -> Result[None, Error]:
        """``POST /rest/api/3/issue/{key}/transitions`` ``{transition: {id}}`` (204)."""
        ...

    async def add_comment(self, key: str, body: JiraJson) -> Result[None, Error]:
        """``POST /rest/api/3/issue/{key}/comment`` ``{body: <ADF>}``."""
        ...

    async def get_comments(self, key: str) -> Result[list[JiraJson], Error]:
        """``GET /rest/api/3/issue/{key}/comment`` → lista de comentários (``body`` em ADF)."""
        ...

    async def assign(self, key: str, account: str) -> Result[None, Error]:
        """``PUT /rest/api/3/issue/{key}/assignee`` ``{accountId}`` (204)."""
        ...

    async def list_recent_comments(self, project: str) -> Result[list[JiraJson], Error]:
        """Comentários recentes do projeto (``issueKey``, ``id``, ``body`` ADF) — alimenta o laço
        do gatilho por comentário (#166). A implementação concreta decide a janela/ordenação."""
        ...


# --- ADF ↔ texto (conversor MÍNIMO, puro) ---------------------------------------------------------
# O corpo da issue no Jira é ADF (Atlassian Document Format), não markdown. Este par cobre só o
# nível de PARÁGRAFO (doc → paragraph → text). TODO(P4): ADF rico (listas, código, painéis, menções)
# é um follow-up; aqui o round-trip preserva texto plano quebrado por parágrafos (linhas em branco).


def text_to_adf(text: str) -> dict[str, Any]:
    """Texto plano → documento ADF. Cada linha vira um parágrafo (linhas vazias viram parágrafo
    vazio, preservando os "saltos"). TODO(P4): suportar ADF rico (listas, code, panels)."""
    paragraphs: list[dict[str, Any]] = []
    for line in text.split("\n"):
        node: dict[str, Any] = {"type": "paragraph", "content": []}
        if line:
            node["content"].append({"type": "text", "text": line})
        paragraphs.append(node)
    return {"type": "doc", "version": 1, "content": paragraphs}


def adf_to_text(adf: JiraJson | None) -> str:
    """Documento ADF → texto plano. Extrai o texto dos nós ``text`` sob ``paragraph`` (recursivo),
    juntando parágrafos por ``\\n``. Nós ricos não suportados são ignorados (só o texto sobrevive).
    TODO(P4): mapear listas/código/menções em vez de descartá-los."""
    if not adf:
        return ""
    lines: list[str] = []
    for node in adf.get("content", []):
        if isinstance(node, Mapping) and node.get("type") == "paragraph":
            lines.append(_adf_inline_text(node))
    return "\n".join(lines)


def _adf_inline_text(node: JiraJson) -> str:
    """Concatena o texto dos nós ``text`` dentro de um nó de bloco (ex.: ``paragraph``)."""
    parts: list[str] = []
    for child in node.get("content", []):
        if not isinstance(child, Mapping):
            continue
        if child.get("type") == "text":
            parts.append(str(child.get("text", "")))
        elif "content" in child:  # nó aninhado (ex.: marca envolvendo texto)
            parts.append(_adf_inline_text(child))
    return "".join(parts)


# --- helpers de tradução Jira → canônico ----------------------------------------------------------
def _issue_number(key: str) -> int:
    """Parte numérica da chave Jira (``PROJ-123`` → ``123``) — preenche os slots ``int`` da porta.
    Chave sem número vira ``0`` (degrada gracioso em vez de estourar)."""
    _, _, tail = key.rpartition("-")
    return int(tail) if tail.isdigit() else 0


def _link_kind(type_name: str, direction: str) -> str | None:
    """Tipo de ligação do Jira + direção (``inward``/``outward``) → ``kind`` canônico, ou ``None``
    quando a ligação não interessa. ``is blocked by`` → ``depends-on``; Epic/parent → ``epic``."""
    name = type_name.strip().lower()
    if name in _BLOCKED_BY_NAMES or (name == "blocks" and direction == "inward"):
        return "depends-on"
    if name in _EPIC_NAMES:
        return "epic"
    return None


class JiraIssueProvider:
    """Implementa ``IssueProvider`` sobre o Jira Cloud (P4 #450). ``workspace`` é a chave do projeto
    (ex.: ``PROJ``). Tipado contra o Protocol estrutural ``JiraClient`` (desacoplado do httpx)."""

    def __init__(
        self,
        client: JiraClient,
        *,
        status_map: Mapping[str, StatusCanonico] | None = None,
        issue_type: str = "Task",
    ) -> None:
        self._client = client
        self._issue_type = issue_type
        # de/para nome-Jira → canônico (§4.2); e o reverso canônico → nome-Jira p/ ``set_status``.
        self._status_map: dict[str, StatusCanonico] = dict(status_map or DEFAULT_STATUS_MAP)
        self._reverse_map: dict[StatusCanonico, str] = {}
        for jira_name, canonico in self._status_map.items():
            self._reverse_map.setdefault(canonico, jira_name)

    @property
    def provider(self) -> str:
        return Provider.JIRA

    # --- tradução Jira → canônico -----------------------------------------------------------------
    def _status_from_name(self, name: str) -> StatusCanonico:
        """Nome de status do Jira → ``StatusCanonico`` pelo de/para injetado (fallback BACKLOG)."""
        return self._status_map.get(name, StatusCanonico.BACKLOG)

    def _to_issue(self, raw: JiraJson) -> Issue:
        key = str(raw.get("key", ""))
        fields: JiraJson = raw.get("fields") or {}
        status_field: JiraJson = fields.get("status") or {}
        category = (status_field.get("statusCategory") or {}).get("key", "")
        assignee_field = fields.get("assignee") or {}
        assignee = assignee_field.get("displayName") or assignee_field.get("accountId") or ""
        return Issue(
            id=IssueId(Provider.JIRA, "", key),
            title=str(fields.get("summary", "")),
            body=adf_to_text(fields.get("description")),
            state="closed" if category == "done" else "open",
            status=self._status_from_name(str(status_field.get("name", ""))),
            labels=list(fields.get("labels") or []),
            assignees=[assignee] if assignee else [],
            url="",
        )

    # --- leitura ----------------------------------------------------------------------------------
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        jql = _JQL_OPEN.format(project=workspace)
        result = await self._client.search_issues(workspace, jql, limit)
        if isinstance(result, Err):
            return result
        return Ok([self._to_issue(raw) for raw in result.value])

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        """Lista leve ``(nº, título)``. O ``int`` é a parte numérica da chave (``PROJ-123``→123)."""
        jql = _JQL_OPEN.format(project=workspace)
        result = await self._client.search_issues(workspace, jql, limit)
        if isinstance(result, Err):
            return result
        rows: list[tuple[int, str]] = []
        for raw in result.value:
            key = str(raw.get("key", ""))
            summary = str((raw.get("fields") or {}).get("summary", ""))
            rows.append((_issue_number(key), summary))
        return Ok(rows)

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """``(comment_id, issue_number, body)``. ``comment_id`` é o id do comentário no Jira;
        ``issue_number`` é a parte numérica da chave; ``body`` é o ADF achatado em texto."""
        result = await self._client.list_recent_comments(workspace)
        if isinstance(result, Err):
            return result
        rows: list[tuple[int, int, str]] = []
        for raw in result.value:
            comment_id = int(str(raw.get("id", "0")) or "0")
            issue_number = _issue_number(str(raw.get("issueKey", "")))
            rows.append((comment_id, issue_number, adf_to_text(raw.get("body"))))
        return Ok(rows)

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        """Arestas nativas a partir dos ``issuelinks`` do Jira. Degrada gracioso (``Ok([])``) se a
        issue não tem ligações. A aresta aponta bloqueador/pai → dependente/filho."""
        links: list[IssueLink] = []
        for issue_id in ids:
            result = await self._client.get_issue(issue_id.key)
            if isinstance(result, Err):
                return result
            fields: JiraJson = result.value.get("fields") or {}
            for raw_link in fields.get("issuelinks") or []:
                if not isinstance(raw_link, Mapping):
                    continue
                link_type: JiraJson = raw_link.get("type") or {}
                type_name = str(link_type.get("name", ""))
                if "inwardIssue" in raw_link:
                    # direção inward: o texto é ``type.inward`` (ex.: "is blocked by").
                    kind = _link_kind(str(link_type.get("inward", type_name)), "inward")
                    other = str((raw_link["inwardIssue"] or {}).get("key", ""))
                else:
                    kind = _link_kind(str(link_type.get("outward", type_name)), "outward")
                    other = str((raw_link.get("outwardIssue") or {}).get("key", ""))
                if kind is None or not other:
                    continue
                # aresta no sentido bloqueador/pai → dependente (a issue consultada é o destino).
                source = IssueId(Provider.JIRA, "", other)
                target = IssueId(Provider.JIRA, "", issue_id.key)
                links.append((source, target, kind))
        return Ok(links)

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        result = await self._client.get_issue(id.key)
        if isinstance(result, Err):
            return result
        return Ok(self._to_issue(result.value))

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        """``closed`` se a categoria do status for ``done``, senão ``open``."""
        result = await self._client.get_issue(id.key)
        if isinstance(result, Err):
            return result
        return Ok(self._to_issue(result.value).state)

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        result = await self._client.get_issue(id.key)
        if isinstance(result, Err):
            return result
        return Ok(list((result.value.get("fields") or {}).get("labels") or []))

    # --- mutação ----------------------------------------------------------------------------------
    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        fields: dict[str, Any] = {
            "project": {"key": workspace},
            "summary": title,
            "description": text_to_adf(body),
            "issuetype": {"name": self._issue_type},
        }
        result = await self._client.create_issue(workspace, {"fields": fields})
        if isinstance(result, Err):
            return result
        key = str(result.value.get("key", ""))
        url = str(result.value.get("self", ""))
        return Ok(IssueRef(id=IssueId(Provider.JIRA, "", key), url=url))

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        fields = {"summary": title, "description": text_to_adf(body)}
        return await self._client.update_issue(id.key, {"fields": fields})

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        """``closed`` transita para o status de categoria Done; ``open`` para o primeiro status cuja
        categoria NÃO é Done. Resolve via ``GET /transitions`` (nada de hard-code)."""
        want_done = state.strip().lower() == "closed"
        return await self._transition_to(
            id, match=lambda cat: cat == "done" if want_done else cat != "done", by="category"
        )

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        """Projeta ``StatusCanonico`` no workflow do Jira: resolve o nome-Jira alvo (de/para) e acha
        a TRANSIÇÃO cujo status-destino bate, então dá ``POST /transitions`` (§4.2)."""
        target_name = self._reverse_map.get(status)
        if target_name is None:
            return Err(Error(kind="invalid_signature", message=f"status sem mapeamento: {status}"))
        return await self._transition_to(id, match=lambda name: name == target_name, by="name")

    async def _transition_to(
        self, id: IssueId, *, match: Callable[[str], bool], by: str
    ) -> Result[None, Error]:
        """Acha entre as transições válidas a que leva ao status desejado (por nome ou categoria)
        e a executa. ``match`` recebe ``to.name`` (``by='name'``) ou ``to.statusCategory.key``
        (``by='category'``)."""
        transitions = await self._client.get_transitions(id.key)
        if isinstance(transitions, Err):
            return transitions
        for transition in transitions.value:
            to_field: JiraJson = transition.get("to") or {}
            candidate = (
                str(to_field.get("name", ""))
                if by == "name"
                else str((to_field.get("statusCategory") or {}).get("key", ""))
            )
            if match(candidate):
                return await self._client.transition_issue(id.key, str(transition.get("id", "")))
        return Err(Error(kind="invalid_signature", message=f"sem transição p/ {by} em {id.key}"))

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        """Adiciona label via update com a operação ``add`` de ``labels`` (semântica do Jira)."""
        return await self._client.update_issue(id.key, {"update": {"labels": [{"add": label}]}})

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        return await self._client.update_issue(id.key, {"update": {"labels": [{"remove": label}]}})

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        return await self._client.assign(id.key, login)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        return await self._client.add_comment(id.key, {"body": text_to_adf(body)})

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        result = await self._client.get_comments(id.key)
        if isinstance(result, Err):
            return result
        return Ok([adf_to_text(raw.get("body")) for raw in result.value])


# --- client HTTP REAL (httpx) ---------------------------------------------------------------------
# ``JiraHttpClient`` satisfaz o Protocol ``JiraClient`` falando com a Jira Cloud REST API v3 via
# httpx. Auth é HTTP Basic (e-mail + API token). O caminho REST NÃO é exercitado no CI com
# credencial real — é testado via ``httpx.MockTransport`` injetando respostas canônicas (ver
# ``tests/test_jira_client.py``). Erros são VALORES: capturamos ``httpx.HTTPError`` e devolvemos
# ``Err(Error("jira", ...))``; nunca levantamos exceção para fluxo de controle.

import httpx  # noqa: E402  (import tardio: mantém o adapter puro no topo do módulo)

from roboto.issues._http import request_with_retry  # noqa: E402

_LOG = logging.getLogger(__name__)

# campos pedidos ao Jira em ``search``/``get`` — o que o ``_to_issue`` do adapter consome.
_ISSUE_FIELDS = ["summary", "description", "status", "labels", "assignee", "issuelinks"]

# teto DURO de páginas que ``search_issues`` segue por ``nextPageToken`` (anti-loop/anti-abuso). Se
# bater nele antes de esgotar o token, logamos um aviso (RNF7: nunca truncar em silêncio).
_JIRA_MAX_PAGES = 20


def _jira_status_err(label: str, exc: httpx.HTTPStatusError) -> Err[Error]:
    """Monta o ``Err`` de um erro HTTP do Jira, embutindo status + corpo (o motivo real)."""
    detalhe = (exc.response.text or "")[:300]
    return Err(Error("jira", f"{label}: {exc.response.status_code} {detalhe}"))


class JiraHttpClient:
    """Client HTTP concreto do Jira Cloud (satisfaz ``JiraClient``). ``base_url`` é o site do Jira
    (ex.: ``https://x.atlassian.net``); o prefixo REST ``/rest/api/3`` é cravado aqui. Auth Basic
    (``email`` + ``api_token``). ``client`` injetável para teste (reusa); sem ele, abre e fecha um
    ``httpx.AsyncClient`` por chamada (padrão ``owns`` do ``GithubAppClient``)."""

    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._auth = httpx.BasicAuth(email, api_token)
        self._client = client
        self._timeout = timeout
        self._sleep = sleep

    def _url(self, path: str) -> str:
        return f"{self._base}/rest/api/3{path}"

    async def search_issues(
        self, project: str, jql: str, limit: int
    ) -> Result[list[JiraJson], Error]:
        """``POST /rest/api/3/search/jql`` com PAGINAÇÃO por ``nextPageToken`` (RNF7): acumula as
        issues de cada página até acabar o token, bater o ``limit`` pedido ou o teto duro de páginas
        (``_JIRA_MAX_PAGES``). Mantém o SHAPE que o adapter consome (a lista de issues). Se truncar
        no teto antes de esgotar o token, loga um aviso (nunca descarta em silêncio além da pág. 1).
        """
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            issues: list[JiraJson] = []
            next_token: str | None = None
            page = 0
            while True:
                token_now = next_token

                async def _thunk(tok: str | None = token_now) -> httpx.Response:
                    return await self._post_search(client, jql, limit, tok)

                resp = await request_with_retry(_thunk, sleep=self._sleep)
                resp.raise_for_status()
                body = resp.json()
                page_issues = body.get("issues") or []
                issues.extend(raw for raw in page_issues if isinstance(raw, Mapping))
                page += 1
                next_token = body.get("nextPageToken")
                if not next_token or len(issues) >= limit or page >= _JIRA_MAX_PAGES:
                    if next_token and len(issues) < limit:
                        _LOG.warning(
                            "search_issues %s: teto de %d páginas atingido com %d issues; "
                            "há MAIS resultados (nextPageToken presente)",
                            project,
                            _JIRA_MAX_PAGES,
                            len(issues),
                        )
                    break
            return Ok(issues)
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"search_issues {project}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"search_issues {project}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def _post_search(
        self, client: httpx.AsyncClient, jql: str, limit: int, next_token: str | None
    ) -> httpx.Response:
        """Faz UM POST de ``/search/jql`` (uma página). Nas páginas seguintes anexa o
        ``nextPageToken`` ao corpo. Thunk do retry — não trata erro aqui (o caller mapeia)."""
        body: dict[str, Any] = {"jql": jql, "maxResults": limit, "fields": _ISSUE_FIELDS}
        if next_token:
            body["nextPageToken"] = next_token
        return await client.post(
            self._url("/search/jql"),
            auth=self._auth,
            headers={"Accept": "application/json"},
            json=body,
        )

    async def get_issue(self, key: str) -> Result[JiraJson, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    self._url(f"/issue/{key}"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    params={"fields": ",".join(_ISSUE_FIELDS)},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(data if isinstance(data, Mapping) else {})
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"get_issue {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"get_issue {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def create_issue(self, project: str, fields: JiraJson) -> Result[JiraJson, Error]:
        # o adapter já passa o dict completo ``{"fields": {...}}`` — repassamos como corpo.
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    self._url("/issue"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    json=dict(fields),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(data if isinstance(data, Mapping) else {})
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"create_issue {project}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"create_issue {project}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def update_issue(self, key: str, fields: JiraJson) -> Result[None, Error]:
        # o adapter passa o dict COMPLETO (``{"fields":...}`` OU ``{"update":...}``) — é o corpo.
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.put(
                    self._url(f"/issue/{key}"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    json=dict(fields),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"update_issue {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"update_issue {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_transitions(self, key: str) -> Result[list[JiraJson], Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    self._url(f"/issue/{key}/transitions"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            # a API devolve ``{transitions: [...]}``; o adapter itera a LISTA de transições.
            transitions = resp.json().get("transitions") or []
            return Ok([raw for raw in transitions if isinstance(raw, Mapping)])
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"get_transitions {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"get_transitions {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def transition_issue(self, key: str, transition_id: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    self._url(f"/issue/{key}/transitions"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    json={"transition": {"id": transition_id}},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"transition_issue {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"transition_issue {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_comment(self, key: str, body: JiraJson) -> Result[None, Error]:
        # ``body`` já é ``{"body": <ADF>}`` montado pelo adapter — é o corpo do POST.
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    self._url(f"/issue/{key}/comment"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    json=dict(body),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"add_comment {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"add_comment {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_comments(self, key: str) -> Result[list[JiraJson], Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    self._url(f"/issue/{key}/comment"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            # a API devolve ``{comments: [...]}``; o adapter itera a LISTA de comentários.
            comments = resp.json().get("comments") or []
            return Ok([raw for raw in comments if isinstance(raw, Mapping)])
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"get_comments {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"get_comments {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def assign(self, key: str, account: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.put(
                    self._url(f"/issue/{key}/assignee"),
                    auth=self._auth,
                    headers={"Accept": "application/json"},
                    json={"accountId": account},
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _jira_status_err(f"assign {key}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("jira", f"assign {key}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_recent_comments(self, project: str) -> Result[list[JiraJson], Error]:
        """Não há endpoint único de "comentários do projeto": buscamos as issues recentes do
        projeto (``ORDER BY updated DESC``) e agregamos os comentários de cada uma, carimbando o
        ``issueKey`` em cada comentário (o adapter lê ``id``/``issueKey``/``body`` de cada). Impl
        mínima e correta; paginação/janela fina é follow-up (ver relatório)."""
        search = await self.search_issues(
            project, _JQL_OPEN.format(project=project), limit=20
        )
        if isinstance(search, Err):
            return search
        out: list[JiraJson] = []
        for issue in search.value:
            key = str(issue.get("key", ""))
            if not key:
                continue
            comments = await self.get_comments(key)
            if isinstance(comments, Err):
                return comments
            for raw in comments.value:
                tagged = dict(raw)
                tagged["issueKey"] = key  # o adapter deriva o número da issue da chave
                out.append(tagged)
        return Ok(out)
