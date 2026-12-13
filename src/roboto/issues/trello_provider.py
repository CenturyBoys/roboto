"""``TrelloIssueProvider`` — ``IssueProvider`` sobre o Trello (Trilha P, P6 #452).

O Trello NÃO tem pull-requests próprios (PR/CI são do code forge, §8.7), então este adapter
implementa SÓ o ``IssueProvider`` — nunca o ``PullRequestProvider``. Ele traduz, por código
determinístico (nunca LLM), o modelo do Trello (um **card** numa **list** de uma **board**)
para/deste modelo **canônico** (``Issue``/``IssueId``/``StatusCanonico``), do mesmo jeito que o
``JiraIssueProvider`` traduz o Jira e o ``MondayIssueProvider`` traduz o monday.

O Trello é o backend MAIS POBRE em estrutura (§5): não tem conceito de campo "status" nem de ligação
nativa (dependência/épico). As decisões de mapeamento abaixo refletem isso.

Identidade (§5): uma "issue" é um **card**. ``workspace`` é o **id da board** e a chave canônica usa
o ``shortLink`` do card: ``IssueId(Provider.TRELLO, "", <shortLink>)`` → string
``trello:<shortLink>`` (sem workspace na string — o shortLink já é único). Onde a porta pede ``int``
(``list_open_issues``/``list_recent_comments``) usamos o ``idShort`` do card (um inteiro por board)
e, para comentários (cujo id é hex de 24 chars), derivamos um inteiro determinístico dos últimos 8
dígitos hex (``int(id[-8:], 16)``) — documentado em cada método.

Mapeamento do modelo (§4.2/§5), config-driven onde faz sentido (nada cravado):
- **corpo** (``body``) ↔ o campo ``desc`` do card. O Trello suporta markdown em ``desc``, então NÃO
  há conversão (ao contrário do ADF do Jira) — round-trip de texto puro.
- **status** ↔ a **LIST em que o card está** (§4.2): não há campo "status" no Trello. O de/para
  ``nome-da-list ↔ StatusCanonico`` é INJETADO (``status_map``), nunca cravado. ``set_status``
  resolve o id da list alvo na board (``get_board_lists``) e MOVE o card (``PUT idList``);
  ``get_issue.status`` lê o nome da list atual pelo de/para (fallback BACKLOG).
- **labels** ↔ labels do card (Trello labels têm ``id``+``name``). ``add_label`` resolve o id do
  label pelo nome na board (``get_board_labels``) e o adiciona (``POST idLabels``);
  ``get_issue_labels`` lê pelos nomes; ``remove_label`` resolve o id e o remove
  (``DELETE idLabels/{id}``).
- **assignee** ↔ membros do card. ``add_assignee`` adiciona um membro (``POST idMembers``) por
  id/username.
- **state**: cards do Trello são abertos ou ``closed`` (o booleano ``closed`` = arquivado).
  ``get_issue_state`` usa o flag ``closed`` como fonte PRIMÁRIA (documentado);
  ``set_issue_state("closed")`` arquiva o card (``PUT closed=true``).
- **links nativos**: o Trello NÃO tem dependência nem épico nativos (§5 explícito).
  ``native_issue_links`` degrada DELIBERADAMENTE para ``Ok([])`` — não é um stub-gap: nossos
  marcadores no ``desc`` + o edge store nativo são a fonte de verdade das arestas, NÃO este adapter.

Modelado a partir da Trello REST API v1 (``https://api.trello.com/1/...``), docs
``developer.atlassian.com/cloud/trello/rest/``:
- listar cards abertos de uma board: ``GET /boards/{id}/cards`` (só cards não-arquivados);
- obter card: ``GET /cards/{id}`` (campos ``id``/``idShort``/``shortLink``/``name``/``desc``/
  ``idList``/``closed``/``idLabels``/``labels``/``idMembers``);
- criar card: ``POST /cards`` ``{idList, name, desc}``;
- editar card: ``PUT /cards/{id}`` (``name``/``desc``/``idList``/``closed``);
- lists da board: ``GET /boards/{id}/lists`` (campos ``id``/``name``);
- comentários: ``POST /cards/{id}/actions/comments`` ``{text}`` e
  ``GET /cards/{id}/actions?filter=commentCard`` (ação com ``id``/``date``/``data.text``);
- labels: ``POST /cards/{id}/idLabels`` / ``DELETE /cards/{id}/idLabels/{idLabel}`` e
  ``GET /boards/{id}/labels`` (``id``/``name``/``color``);
- membros: ``POST /cards/{id}/idMembers``.
Auth é por ``key``+``token`` em query (OAuth1 para apps de usuário) — tratado no client HTTP
concreto, NÃO aqui; nenhum segredo vive neste módulo.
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

# JSON cru do Trello é uma árvore livre; tipamos como Mapping/Any no limite do client.
TrelloJson = Mapping[str, Any]

# de/para padrão nome-da-list → StatusCanonico (§4.2). SOBRESCRITÍVEL por board via ``status_map``
# no construtor; este é só um default sensato para um quadro Kanban comum.
DEFAULT_STATUS_MAP: dict[str, StatusCanonico] = {
    "Backlog": StatusCanonico.BACKLOG,
    "To Do": StatusCanonico.TO_DO,
    "Doing": StatusCanonico.IN_PROGRESS,
    "Review": StatusCanonico.IN_REVIEW,
    "Blocked": StatusCanonico.BLOCKED,
    "Done": StatusCanonico.DONE,
}


class TrelloClient(Protocol):
    """Só os métodos da Trello REST API que o adapter consome (Protocol ESTRUTURAL) — mantém o
    adapter desacoplado do client HTTP concreto (httpx) e testável com um fake. Cada método devolve
    ``Result`` com o JSON cru do Trello (ou ``None`` quando a API não retorna corpo relevante)."""

    async def list_cards(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/cards`` → cards ABERTOS (não-arquivados) da board."""
        ...

    async def get_card(self, card_id: str) -> Result[TrelloJson, Error]:
        """``GET /cards/{id}`` → o card (``id``/``idShort``/``shortLink``/``name``/``desc``/
        ``idList``/``closed``/``idLabels``/``labels``/``idMembers``)."""
        ...

    async def create_card(
        self, list_id: str, name: str, desc: str
    ) -> Result[TrelloJson, Error]:
        """``POST /cards`` ``{idList, name, desc}`` → o card criado."""
        ...

    async def update_card(self, card_id: str, fields: TrelloJson) -> Result[None, Error]:
        """``PUT /cards/{id}`` — altera ``name``/``desc``/``idList``/``closed``."""
        ...

    async def get_board_lists(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/lists`` → as lists da board (``id``/``name``)."""
        ...

    async def add_comment(self, card_id: str, text: str) -> Result[None, Error]:
        """``POST /cards/{id}/actions/comments`` ``{text}``."""
        ...

    async def get_comments(self, card_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /cards/{id}/actions?filter=commentCard`` → ações de comentário (``id``/``date``/
        ``data.text``)."""
        ...

    async def add_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        """``POST /cards/{id}/idLabels`` ``{value: label_id}``."""
        ...

    async def remove_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        """``DELETE /cards/{id}/idLabels/{label_id}``."""
        ...

    async def get_board_labels(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/labels`` → labels da board (``id``/``name``/``color``)."""
        ...

    async def add_member(self, card_id: str, member: str) -> Result[None, Error]:
        """``POST /cards/{id}/idMembers`` ``{value: member}`` (id ou username)."""
        ...

    async def list_recent_comments(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """Comentários recentes da board (ação com ``id``, ``card_idShort``, ``data.text``) —
        alimenta o gatilho por comentário (#166). A implementação concreta decide janela/ordem."""
        ...


# --- helpers de tradução Trello → canônico --------------------------------------------------------
def _comment_int_id(raw_id: str) -> int:
    """Id de comentário do Trello (hex de 24 chars) → inteiro determinístico, para preencher o slot
    ``int`` da porta. Usa os últimos 8 dígitos hex (``int(id[-8:], 16)``) — estável e barato. Id
    inválido/vazio degrada gracioso para ``0``."""
    tail = (raw_id or "")[-8:]
    try:
        return int(tail, 16)
    except ValueError:
        return 0


class TrelloIssueProvider:
    """Implementa ``IssueProvider`` sobre o Trello (P6 #452). ``workspace`` é o **id da board**. A
    chave canônica usa o ``shortLink`` do card. Tipado contra o Protocol estrutural ``TrelloClient``
    (desacoplado do httpx). O de/para nome-da-list ↔ status é injetado — nada cravado (§4.2)."""

    def __init__(
        self,
        client: TrelloClient,
        *,
        status_map: Mapping[str, StatusCanonico] | None = None,
    ) -> None:
        self._client = client
        # de/para nome-da-list → canônico (§4.2); e o reverso canônico → nome-da-list p/ set_status.
        self._status_map: dict[str, StatusCanonico] = dict(status_map or DEFAULT_STATUS_MAP)
        self._reverse_map: dict[StatusCanonico, str] = {}
        for list_name, canonico in self._status_map.items():
            self._reverse_map.setdefault(canonico, list_name)

    @property
    def provider(self) -> str:
        return Provider.TRELLO

    # --- tradução Trello → canônico ---------------------------------------------------------------
    def _status_from_list(self, list_name: str) -> StatusCanonico:
        """Nome da list do card → ``StatusCanonico`` pelo de/para injetado (fallback BACKLOG)."""
        return self._status_map.get(list_name, StatusCanonico.BACKLOG)

    def _to_issue(self, raw: TrelloJson, list_name: str) -> Issue:
        """Card cru + nome da list (resolvido fora) → ``Issue`` canônica."""
        short_link = str(raw.get("shortLink", ""))
        labels = [
            str(label.get("name", ""))
            for label in raw.get("labels") or []
            if isinstance(label, Mapping) and label.get("name")
        ]
        return Issue(
            id=IssueId(Provider.TRELLO, "", short_link),
            title=str(raw.get("name", "")),
            body=str(raw.get("desc", "")),  # desc já é markdown no Trello — sem conversão
            state="closed" if raw.get("closed") else "open",
            status=self._status_from_list(list_name),
            labels=labels,
            assignees=[str(m) for m in raw.get("idMembers") or []],
            url=str(raw.get("url", "")),
        )

    async def _list_name(self, board_id: str, list_id: str) -> str:
        """Resolve o NOME da list ``list_id`` na board (vazio se não achar / em erro)."""
        result = await self._client.get_board_lists(board_id)
        if isinstance(result, Err):
            return ""
        for lst in result.value:
            if isinstance(lst, Mapping) and str(lst.get("id", "")) == list_id:
                return str(lst.get("name", ""))
        return ""

    # --- leitura ----------------------------------------------------------------------------------
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        """Cards abertos (não-arquivados) da board, COM corpo. A list de cada card é resolvida pelos
        ids das lists da board (uma só chamada), para mapear o status."""
        cards = await self._client.list_cards(workspace)
        if isinstance(cards, Err):
            return cards
        lists = await self._client.get_board_lists(workspace)
        if isinstance(lists, Err):
            return lists
        names_by_id = {
            str(lst.get("id", "")): str(lst.get("name", ""))
            for lst in lists.value
            if isinstance(lst, Mapping)
        }
        issues: list[Issue] = []
        for raw in cards.value[:limit]:
            if not isinstance(raw, Mapping) or raw.get("closed"):
                continue
            issues.append(self._to_issue(raw, names_by_id.get(str(raw.get("idList", "")), "")))
        return Ok(issues)

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        """Lista leve ``(nº, título)``. O ``int`` é o ``idShort`` do card (um inteiro por board)."""
        cards = await self._client.list_cards(workspace)
        if isinstance(cards, Err):
            return cards
        rows: list[tuple[int, str]] = []
        for raw in cards.value[:limit]:
            if not isinstance(raw, Mapping) or raw.get("closed"):
                continue
            id_short = raw.get("idShort")
            number = int(id_short) if isinstance(id_short, int) else 0
            rows.append((number, str(raw.get("name", ""))))
        return Ok(rows)

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """``(comment_id, card_idShort, body)``. ``comment_id`` é o id hex do comentário derivado em
        inteiro determinístico (``int(id[-8:], 16)``); ``card_idShort`` é o ``idShort`` do card da
        ação; ``body`` é o texto do comentário (``data.text``)."""
        result = await self._client.list_recent_comments(workspace)
        if isinstance(result, Err):
            return result
        rows: list[tuple[int, int, str]] = []
        for raw in result.value:
            if not isinstance(raw, Mapping):
                continue
            card_short = raw.get("card_idShort")
            data: TrelloJson = raw.get("data") or {}
            rows.append(
                (
                    _comment_int_id(str(raw.get("id", ""))),
                    int(card_short) if isinstance(card_short, int) else 0,
                    str(data.get("text", "")),
                )
            )
        return Ok(rows)

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        """O Trello NÃO tem ligação nativa (dependência/épico) — §5 explícito. Degrada
        DELIBERADAMENTE para ``Ok([])``: NÃO é stub-gap. As arestas do grafo do fleet vêm dos nossos
        marcadores no ``desc`` + do edge store nativo, não deste adapter."""
        return Ok([])

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        result = await self._client.get_card(id.key)
        if isinstance(result, Err):
            return result
        list_name = await self._list_name(
            str(result.value.get("idBoard", "")), str(result.value.get("idList", ""))
        )
        return Ok(self._to_issue(result.value, list_name))

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        """Estado bruto pelo flag ``closed`` do card (fonte PRIMÁRIA — §5): ``closed`` se arquivado,
        senão ``open``."""
        result = await self._client.get_card(id.key)
        if isinstance(result, Err):
            return result
        return Ok("closed" if result.value.get("closed") else "open")

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
        result = await self._client.get_card(id.key)
        if isinstance(result, Err):
            return result
        return Ok(
            [
                str(label.get("name", ""))
                for label in result.value.get("labels") or []
                if isinstance(label, Mapping) and label.get("name")
            ]
        )

    # --- mutação ----------------------------------------------------------------------------------
    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        """Cria um card na list mapeada para ``BACKLOG`` na board ``workspace`` (ponto de entrada do
        Kanban). O ``desc`` recebe o corpo (markdown) direto — sem conversão."""
        list_id = await self._resolve_list_id(workspace, StatusCanonico.BACKLOG)
        if isinstance(list_id, Err):
            return list_id
        result = await self._client.create_card(list_id.value, title, body)
        if isinstance(result, Err):
            return result
        short_link = str(result.value.get("shortLink", ""))
        url = str(result.value.get("url", ""))
        return Ok(IssueRef(id=IssueId(Provider.TRELLO, "", short_link), url=url))

    async def update_issue(self, id: IssueId, *, title: str, body: str) -> Result[None, Error]:
        """Atualiza ``name`` e ``desc`` (markdown direto)."""
        return await self._client.update_card(id.key, {"name": title, "desc": body})

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        """``closed`` ARQUIVA o card (``PUT closed=true``); ``open`` o desarquiva (false)."""
        closed = state.strip().lower() == "closed"
        return await self._client.update_card(id.key, {"closed": closed})

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        """Projeta ``StatusCanonico`` MOVENDO o card para a list mapeada (§4.2): resolve o id da
        list alvo na board e dá ``PUT idList``. Sem mapeamento/list → erro (não move às cegas). O id
        da board vem do próprio card (``idBoard``), pois a chave canônica do Trello não leva board.
        """
        card = await self._client.get_card(id.key)
        if isinstance(card, Err):
            return card
        board_id = str(card.value.get("idBoard", ""))
        list_id = await self._resolve_list_id(board_id, status)
        if isinstance(list_id, Err):
            return list_id
        return await self._client.update_card(id.key, {"idList": list_id.value})

    async def _resolve_list_id(
        self, board_id: str, status: StatusCanonico
    ) -> Result[str, Error]:
        """Resolve o id da list cujo nome mapeia para ``status`` na board. Erro se o status não tem
        de/para ou a list não existe na board (não escreve/move às cegas)."""
        target_name = self._reverse_map.get(status)
        if target_name is None:
            return Err(Error(kind="invalid_signature", message=f"status sem mapeamento: {status}"))
        lists = await self._client.get_board_lists(board_id)
        if isinstance(lists, Err):
            return lists
        for lst in lists.value:
            if isinstance(lst, Mapping) and str(lst.get("name", "")) == target_name:
                return Ok(str(lst.get("id", "")))
        return Err(Error(kind="effect", message=f"list '{target_name}' ausente na board"))

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]:
        """Resolve o id do label pelo NOME na board do card e o adiciona (``POST idLabels``). Sem o
        label na board → erro (o Trello não cria label avulso neste adapter — follow-up)."""
        label_id = await self._resolve_label_id(id, label)
        if isinstance(label_id, Err):
            return label_id
        return await self._client.add_label(id.key, label_id.value)

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]:
        """Resolve o id do label pelo NOME e o remove (``DELETE idLabels/{id}``)."""
        label_id = await self._resolve_label_id(id, label)
        if isinstance(label_id, Err):
            return label_id
        return await self._client.remove_label(id.key, label_id.value)

    async def _resolve_label_id(self, id: IssueId, name: str) -> Result[str, Error]:
        """Id do label pelo NOME na board do card (``get_board_labels``). Erro se não existir."""
        card = await self._client.get_card(id.key)
        if isinstance(card, Err):
            return card
        board_id = str(card.value.get("idBoard", ""))
        labels = await self._client.get_board_labels(board_id)
        if isinstance(labels, Err):
            return labels
        for label in labels.value:
            if isinstance(label, Mapping) and str(label.get("name", "")) == name:
                return Ok(str(label.get("id", "")))
        return Err(Error(kind="effect", message=f"label '{name}' não existe na board {board_id}"))

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        """Adiciona ``login`` (id ou username) como membro do card (``POST idMembers``)."""
        return await self._client.add_member(id.key, login)

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        """Posta um comentário no card (``POST actions/comments``)."""
        return await self._client.add_comment(id.key, body)

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        """Textos dos comentários do card (``data.text`` de cada ação ``commentCard``)."""
        result = await self._client.get_comments(id.key)
        if isinstance(result, Err):
            return result
        texts: list[str] = []
        for raw in result.value:
            if not isinstance(raw, Mapping):
                continue
            data: TrelloJson = raw.get("data") or {}
            texts.append(str(data.get("text", "")))
        return Ok(texts)


# --- client HTTP REAL (httpx) ---------------------------------------------------------------------
# ``TrelloHttpClient`` satisfaz o Protocol ``TrelloClient`` falando com a Trello REST API v1 via
# httpx. Auth é ``key`` + ``token`` em QUERY PARAMS em TODA requisição (dict ``params`` compartilha-
# do, mesclado com os params específicos de cada chamada). O caminho REST NÃO é exercitado no CI com
# credencial real — é testado via ``httpx.MockTransport`` injetando respostas canônicas (ver
# ``tests/test_trello_client.py``). Erros são VALORES: capturamos ``httpx.HTTPError`` e devolvemos
# ``Err(Error("trello", ...))``; nunca levantamos exceção para fluxo de controle.

import httpx  # noqa: E402  (import tardio: mantém o adapter puro no topo do módulo)

from roboto.issues._http import request_with_retry  # noqa: E402

_LOG = logging.getLogger(__name__)

_BASE = "https://api.trello.com/1"

# campos pedidos ao Trello no ``get_card`` — o que o ``_to_issue`` do adapter consome.
_CARD_FIELDS = "idShort,shortLink,name,desc,idList,idBoard,closed,idLabels,url"

# o Trello CAPA o tamanho da página em 1000; pedimos ``_TRELLO_PAGE`` e, quando a página vem cheia,
# seguimos com ``before=<id do último>`` até uma página curta ou o teto DURO de páginas/itens.
_TRELLO_PAGE = 1000
_TRELLO_MAX_PAGES = 20
# janela FIXA de labels da board (o Trello capa labels em 1000; uma board jamais chega perto).
_TRELLO_LABELS_LIMIT = 1000
# janela FIXA de comentários recentes da board (gatilho por comentário #166 só quer os RECENTES).
_TRELLO_COMMENTS_LIMIT = 1000


def _trello_status_err(label: str, exc: httpx.HTTPStatusError) -> Err[Error]:
    """Monta o ``Err`` de um erro HTTP do Trello, embutindo status + corpo (o motivo real)."""
    detalhe = (exc.response.text or "")[:300]
    return Err(Error("trello", f"{label}: {exc.response.status_code} {detalhe}"))


class TrelloHttpClient:
    """Client HTTP concreto do Trello (satisfaz ``TrelloClient``). Auth por ``key`` + ``token`` em
    query params em toda chamada. ``client`` injetável para teste (reusa); sem ele, abre e fecha um
    ``httpx.AsyncClient`` por chamada (padrão ``owns``)."""

    def __init__(
        self,
        key: str,
        token: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._auth_params = {"key": key, "token": token}
        self._client = client
        self._timeout = timeout
        self._sleep = sleep

    def _params(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """``key``/``token`` SEMPRE + os params específicos da chamada."""
        params = dict(self._auth_params)
        if extra:
            params.update({k: v for k, v in extra.items()})
        return params

    async def list_cards(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/cards?limit=1000`` com PAGINAÇÃO por ``before=<id do último>`` (RNF7):
        o Trello CAPA o tamanho da página, então seguimos páginas até uma vir CURTA (< limite =
        acabou) ou bater o teto duro (``_TRELLO_MAX_PAGES``). Mantém o SHAPE que o adapter consome
        (array de cards). Se truncar no teto com página cheia, loga um aviso (nunca em silêncio)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            cards: list[TrelloJson] = []
            before: str | None = None
            pages = 0
            while True:
                extra = {"limit": str(_TRELLO_PAGE)}
                if before:
                    extra["before"] = before

                async def _thunk(e: dict[str, str] = extra) -> httpx.Response:
                    return await client.get(
                        f"{_BASE}/boards/{board_id}/cards", params=self._params(e)
                    )

                resp = await request_with_retry(_thunk, sleep=self._sleep)
                resp.raise_for_status()
                page = [raw for raw in resp.json() if isinstance(raw, Mapping)]
                cards.extend(page)
                pages += 1
                if len(page) < _TRELLO_PAGE or pages >= _TRELLO_MAX_PAGES:
                    if len(page) >= _TRELLO_PAGE and pages >= _TRELLO_MAX_PAGES:
                        _LOG.warning(
                            "list_cards %s: teto de %d páginas atingido com %d cards; há MAIS",
                            board_id,
                            _TRELLO_MAX_PAGES,
                            len(cards),
                        )
                    break
                before = str(page[-1].get("id", "")) or None
                if before is None:
                    break
            return Ok(cards)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"list_cards {board_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"list_cards {board_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_card(self, card_id: str) -> Result[TrelloJson, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            # ``labels=true`` traz os objetos de label (id+name); ``idMembers`` vem nos fields.
            resp = await request_with_retry(
                lambda: client.get(
                    f"{_BASE}/cards/{card_id}",
                    params=self._params(
                        {"fields": _CARD_FIELDS, "labels": "true", "members": "false"}
                    ),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(data if isinstance(data, Mapping) else {})
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"get_card {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"get_card {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def create_card(
        self, list_id: str, name: str, desc: str
    ) -> Result[TrelloJson, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    f"{_BASE}/cards",
                    params=self._params({"idList": list_id, "name": name, "desc": desc}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(data if isinstance(data, Mapping) else {})
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"create_card {list_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"create_card {list_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def update_card(self, card_id: str, fields: TrelloJson) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            # ``fields`` (name/desc/idList/closed) vão como query params; bool → "true"/"false".
            extra = {
                k: ("true" if v is True else "false" if v is False else str(v))
                for k, v in fields.items()
            }
            resp = await request_with_retry(
                lambda: client.put(f"{_BASE}/cards/{card_id}", params=self._params(extra)),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"update_card {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"update_card {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_board_lists(self, board_id: str) -> Result[list[TrelloJson], Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    f"{_BASE}/boards/{board_id}/lists",
                    params=self._params({"fields": "id,name"}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok([raw for raw in data if isinstance(raw, Mapping)])
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"get_board_lists {board_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"get_board_lists {board_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_comment(self, card_id: str, text: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    f"{_BASE}/cards/{card_id}/actions/comments",
                    params=self._params({"text": text}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"add_comment {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"add_comment {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_comments(self, card_id: str) -> Result[list[TrelloJson], Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    f"{_BASE}/cards/{card_id}/actions",
                    params=self._params({"filter": "commentCard"}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok([raw for raw in data if isinstance(raw, Mapping)])
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"get_comments {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"get_comments {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    f"{_BASE}/cards/{card_id}/idLabels",
                    params=self._params({"value": label_id}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"add_label {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"add_label {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def remove_label(self, card_id: str, label_id: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.delete(
                    f"{_BASE}/cards/{card_id}/idLabels/{label_id}", params=self._params()
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"remove_label {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"remove_label {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_board_labels(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/labels?limit=1000`` — passa um ``limit`` EXPLÍCITO (RNF7: sem cap
        silencioso). Uma board jamais tem mais labels que o teto do Trello (1000), então não há
        paginação por ``before`` aqui — o ``limit`` explícito já cobre a completude. Retry 429/5xx.
        """
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.get(
                    f"{_BASE}/boards/{board_id}/labels",
                    params=self._params(
                        {"fields": "id,name,color", "limit": str(_TRELLO_LABELS_LIMIT)}
                    ),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok([raw for raw in data if isinstance(raw, Mapping)])
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"get_board_labels {board_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"get_board_labels {board_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_member(self, card_id: str, member: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(
                lambda: client.post(
                    f"{_BASE}/cards/{card_id}/idMembers",
                    params=self._params({"value": member}),
                ),
                sleep=self._sleep,
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"add_member {card_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"add_member {card_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_recent_comments(self, board_id: str) -> Result[list[TrelloJson], Error]:
        """``GET /boards/{id}/actions?filter=commentCard&limit=1000`` com PAGINAÇÃO por
        ``before=<id da última ação>`` (RNF7): o Trello CAPA actions por página, então seguimos
        páginas até uma vir CURTA (acabou) ou bater o teto duro (``_TRELLO_MAX_PAGES``). O adapter
        lê ``card_idShort`` (achatado de ``data.card.idShort``), ``id`` e ``data.text``; achatamos o
        ``idShort`` do card aninhado para o topo do dict de cada ação. Se truncar, loga. Retry."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            out: list[TrelloJson] = []
            before: str | None = None
            pages = 0
            while True:
                extra = {"filter": "commentCard", "limit": str(_TRELLO_COMMENTS_LIMIT)}
                if before:
                    extra["before"] = before

                async def _thunk(e: dict[str, str] = extra) -> httpx.Response:
                    return await client.get(
                        f"{_BASE}/boards/{board_id}/actions", params=self._params(e)
                    )

                resp = await request_with_retry(_thunk, sleep=self._sleep)
                resp.raise_for_status()
                page = [raw for raw in resp.json() if isinstance(raw, Mapping)]
                for raw in page:
                    action = dict(raw)
                    data = action.get("data")
                    card = data.get("card") if isinstance(data, Mapping) else None
                    if isinstance(card, Mapping) and isinstance(card.get("idShort"), int):
                        action["card_idShort"] = card["idShort"]  # achata p/ a forma do adapter
                    out.append(action)
                pages += 1
                if len(page) < _TRELLO_COMMENTS_LIMIT or pages >= _TRELLO_MAX_PAGES:
                    if len(page) >= _TRELLO_COMMENTS_LIMIT and pages >= _TRELLO_MAX_PAGES:
                        _LOG.warning(
                            "list_recent_comments %s: teto de %d páginas atingido com %d ações; "
                            "há MAIS",
                            board_id,
                            _TRELLO_MAX_PAGES,
                            len(out),
                        )
                    break
                before = str(page[-1].get("id", "")) or None
                if before is None:
                    break
            return Ok(out)
        except httpx.HTTPStatusError as exc:
            return _trello_status_err(f"list_recent_comments {board_id}", exc)
        except httpx.HTTPError as exc:
            return Err(Error("trello", f"list_recent_comments {board_id}: {exc}"))
        finally:
            if owns:
                await client.aclose()
