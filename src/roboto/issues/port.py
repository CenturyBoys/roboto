"""Modelo canônico de issue + porta ``IssueProvider`` (Trilha P, provedores de issue).

A issue deixa de **ser** o GitHub. Um ``IssueProvider`` é o adapter de um backend de issues (GitHub,
Jira, Monday, Trello ou o nativo); o host consome só o modelo **canônico** (``Issue``, ``IssueId``,
``StatusCanonico``). Cada adapter traduz, por **código determinístico** (nunca LLM), o modelo do seu
backend para/deste canônico.

Espelha o precedente do motor de coding (``engines/port.py``, D22): um protocolo mínimo comum que
todo provedor atende. A lógica agnóstica (grafo de deps, projeção de status, gates DoR/DoD, second
brain) fala só o canônico — não assume mais que a issue é um inteiro ``#N`` nem que status é label.

Esta é a **Fatia 0** (P0, #446): o modelo e a porta são ADITIVOS — nenhum callsite re-threadado
ainda (isso é a P1), exceto a projeção de status, que passa a produzir o ``StatusCanonico`` e dela
derivar a label `status:*` (saída idêntica à de hoje).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from roboto.orchestrator.model import Error
from roboto.result import Result


class Provider(StrEnum):
    """Backends de issue suportados. O valor é o prefixo do ``IssueId`` canônico."""

    GITHUB = "gh"
    NATIVE = "native"
    JIRA = "jira"
    MONDAY = "monday"
    TRELLO = "trello"


# provedores cuja chave é um número de issue dentro de um repo (``<ws>#<n>``) — os demais usam
# ``<ws>/<key>`` (Monday) ou só ``<key>`` (Jira/Trello). Centralizado p/ o round-trip de IssueId.
_HASH_PROVIDERS: frozenset[str] = frozenset({Provider.GITHUB, Provider.NATIVE})


@dataclass(frozen=True)
class IssueId:
    """Identidade da issue **qualificada por provedor** — a chave de junção interna do fleet.

    Forma canônica (string): ``<provider>:<workspace><sep><key>``, onde ``sep`` é ``#`` para
    GitHub/nativo (``gh:org/app#442``), ``/`` para provedor com workspace sem número (``monday:``) e
    ausente sem workspace (``jira:PROJ-123``). ``run.issue_id`` guarda esta string (já é ``TEXT`` no
    schema). Valor legado **sem** prefixo de provedor é lido como GitHub (retrocompat).
    """

    provider: str
    workspace: str  # repo (gh/native), board (monday), vazio (jira/trello sem board)
    key: str  # número (gh/native) ou chave nativa (PROJ-123, cardShortLink, item id)

    @classmethod
    def github(cls, repo: str, number: int | str) -> IssueId:
        return cls(Provider.GITHUB, repo, str(number).lstrip("#"))

    @classmethod
    def native(cls, repo: str, number: int | str) -> IssueId:
        return cls(Provider.NATIVE, repo, str(number).lstrip("#"))

    @classmethod
    def parse(cls, raw: str, *, default_repo: str = "") -> IssueId:
        """Parseia a forma canônica. Sem prefixo de provedor (``:``), interpreta como número de
        issue legado do GitHub (``#442`` / ``442``), usando ``default_repo`` como workspace."""
        text = (raw or "").strip()
        if ":" not in text:
            return cls(Provider.GITHUB, default_repo, text.lstrip("#"))
        provider, rest = text.split(":", 1)
        if "#" in rest:
            workspace, key = rest.rsplit("#", 1)
        elif "/" in rest:
            workspace, key = rest.rsplit("/", 1)
        else:
            workspace, key = "", rest
        return cls(provider, workspace, key)

    def canonical(self) -> str:
        """Forma canônica em string (round-trip com ``parse``)."""
        if not self.workspace:
            return f"{self.provider}:{self.key}"
        separator = "#" if self.provider in _HASH_PROVIDERS else "/"
        return f"{self.provider}:{self.workspace}{separator}{self.key}"

    def short_label(self) -> str:
        """Rótulo curto p/ UI/logs no vocabulário do provedor (``#442``, ``PROJ-123``)."""
        if self.provider in _HASH_PROVIDERS:
            return f"#{self.key}"
        return self.key

    @property
    def is_github(self) -> bool:
        return self.provider == Provider.GITHUB

    @property
    def number(self) -> int:
        """Número da issue (só para provedores de chave numérica: GitHub/nativo)."""
        return int(self.key)

    def __str__(self) -> str:
        return self.canonical()


class StatusCanonico(StrEnum):
    """Vocabulário de status do fleet, independente de provedor. Cada adapter mapeia de/para o termo
    nativo (label do GitHub, workflow do Jira, coluna do Monday, lista do Trello)."""

    BACKLOG = "backlog"
    TO_DO = "to-do"
    IN_PROGRESS = "in-progress"
    IN_REVIEW = "in-review"
    BLOCKED = "blocked"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"


_GITHUB_STATUS_PREFIX = "status:"


def to_github_label(status: StatusCanonico) -> str:
    """``StatusCanonico`` → label ``status:*`` do GitHub (o adapter GitHub escreve isto)."""
    return f"{_GITHUB_STATUS_PREFIX}{status.value}"


def from_github_label(label: str) -> StatusCanonico | None:
    """Label ``status:*`` → ``StatusCanonico`` (None se não for um status conhecido)."""
    text = (label or "").strip().lower()
    if not text.startswith(_GITHUB_STATUS_PREFIX):
        return None
    try:
        return StatusCanonico(text[len(_GITHUB_STATUS_PREFIX) :])
    except ValueError:
        return None


@dataclass(frozen=True)
class Issue:
    """Issue canônica — o que a lógica agnóstica enxerga, qualquer que seja o backend."""

    id: IssueId
    title: str
    body: str  # markdown canônico (o adapter converte ADF/HTML↔md quando preciso)
    state: str = "open"  # open | closed
    status: StatusCanonico | None = None
    labels: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)
    url: str = ""
    author: str = ""  # login de quem abriu (p/ pular issue de BOT); "" = desconhecido/outro forge

    @property
    def provider(self) -> str:
        return self.id.provider


def is_bot_login(login: str) -> bool:
    """`True` se o login é de um BOT de automação (renovate/dependabot/github-actions, sufixo
    ``[bot]`` ou forma ``app/<nome>``). Regra ÚNICA e determinística, igual à de pular PR de bot no
    poller. Vazio → False (não dá p/ afirmar bot sem o autor)."""
    low = (login or "").strip().lower()
    if not low:
        return False
    return (
        low.endswith("[bot]")
        or low.startswith("app/")
        or "renovate" in low
        or "dependabot" in low
        or "github-actions" in low
    )


def is_bot_issue(issue: Issue) -> bool:
    """A issue foi aberta por um BOT (ex.: o "Dependency Dashboard" do Renovate)? A frota NÃO deve
    refinar/implementar essas — não são tarefa (gasta token, abre PR à toa). Espelha o
    `is_bot_author` que já pula PR de bot no poller. (#455)"""
    return is_bot_login(issue.author)


@dataclass(frozen=True)
class IssueRef:
    """Referência leve a uma issue recém-criada (análogo canônico do ``github.IssueRef``)."""

    id: IssueId
    url: str = ""


# aresta do grafo entre duas issues canônicas (sentido pai/bloqueador → dependente), mesmo ``kind``
# de ``app/issue_graph`` (epic-child | depends-on | subissue-native | xref).
IssueLink = tuple[IssueId, IssueId, str]


class IssueProvider(Protocol):
    """Contrato mínimo comum de um backend de issues. Toda operação que pode falhar devolve
    ``Result`` (D1) — adapters não lançam exceção para fluxo de controle."""

    @property
    def provider(self) -> str: ...

    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]:
        """Issues abertas COM corpo (necessário p/ parsear nossas deps/épico)."""
        ...

    async def list_open_issues(
        self, workspace: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        """Lista LEVE de issues abertas — só ``(nº, título)``, SEM o corpo. Barata: alimenta o
        comando "issues" (listar no chat) e o dedup do refino. Distinta de ``list_open_issues_full``
        (que traz ``Issue`` completo, com corpo, para parsear deps/épico)."""
        ...

    async def list_recent_comments(
        self, workspace: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """``(comment_id, issue_number, body)`` dos comentários recentes do repo — alimenta o laço
        do gatilho por comentário ``@potter <comando>`` (#166), que faz polling sem webhook."""
        ...

    async def native_issue_links(
        self, workspace: str, ids: Sequence[IssueId]
    ) -> Result[list[IssueLink], Error]:
        """Arestas NATIVAS de ligação (sub-issue/epic-link/dependency), quando o provedor as tem.
        Degrada gracioso: provedor sem ligação nativa devolve ``Ok([])``."""
        ...

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]: ...

    async def get_issue_state(self, id: IssueId) -> Result[str, Error]:
        """Estado bruto: ``open`` | ``closed``."""
        ...

    async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]: ...

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]: ...

    async def update_issue(
        self, id: IssueId, *, title: str, body: str
    ) -> Result[None, Error]: ...

    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]:
        """Abre/fecha a issue (``open`` | ``closed``)."""
        ...

    async def set_status(self, id: IssueId, status: StatusCanonico) -> Result[None, Error]:
        """Projeta o ``StatusCanonico`` no termo nativo do provedor (label/workflow/coluna)."""
        ...

    async def add_label(self, id: IssueId, label: str) -> Result[None, Error]: ...

    async def remove_label(self, id: IssueId, label: str) -> Result[None, Error]: ...

    async def add_assignee(self, id: IssueId, login: str) -> Result[None, Error]:
        """Atribui ``login`` como assignee (o fleet 'levanta a mão' ao assumir — #150).
        Best-effort: o chamador loga e segue em erro (não barra o ciclo)."""
        ...

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        """Posta um comentário (trilha/aviso) na issue."""
        ...

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]:
        """Corpos dos comentários da issue (índice de filhas, marcadores, trilha)."""
        ...


@dataclass(frozen=True)
class PrId:
    """Identidade de um PR/merge-request no **code forge** (GitHub/GitLab). Análogo ao ``IssueId``,
    mas de um port SEPARADO (§8.7): PR/CI pertencem ao forge, não ao provedor de issue (que pode ser
    Jira/Monday/Trello, sem PR)."""

    provider: str
    workspace: str  # repo (``org/app``)
    number: int

    @classmethod
    def github(cls, repo: str, number: int) -> PrId:
        return cls(Provider.GITHUB, repo, int(number))

    def short_label(self) -> str:
        return f"#{self.number}"


@dataclass(frozen=True)
class PrRef:
    """Referência a um PR recém-aberto."""

    id: PrId
    url: str = ""


# comentário inline de review: (caminho, linha, corpo).
ReviewComment = tuple[str, int, str]


class PullRequestProvider(Protocol):
    """Contrato do **code forge** p/ pull-requests e CI (D §8.7). Ortogonal ao ``IssueProvider``: o
    adapter GitHub implementa ambos; provedores de issue puros (Jira/Monday/Trello) implementam só o
    ``IssueProvider``. ``workspace`` é o repo. Toda operação falível devolve ``Result`` (D1)."""

    @property
    def provider(self) -> str: ...

    async def open_pr(
        self, workspace: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[PrRef, Error]: ...

    async def get_pr(self, id: PrId) -> Result[tuple[str, str], Error]:
        """``(título, corpo)`` do PR."""
        ...

    async def get_pr_diff(self, id: PrId) -> Result[str, Error]: ...

    async def get_pr_head(self, id: PrId) -> Result[str, Error]:
        """SHA do head do PR."""
        ...

    async def comment_pr(self, id: PrId, body: str) -> Result[None, Error]: ...

    async def get_pr_comments(self, id: PrId) -> Result[list[str], Error]: ...

    async def submit_review(
        self, id: PrId, body: str, comments: list[ReviewComment]
    ) -> Result[None, Error]: ...

    async def add_pr_label(self, id: PrId, label: str) -> Result[None, Error]: ...

    async def mark_pr_ready(self, id: PrId) -> Result[None, Error]: ...

    async def find_open_pr(
        self, workspace: str, head_branch: str
    ) -> Result[PrId | None, Error]: ...

    async def list_open_prs_titled(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        """(número, título, autor) dos PRs abertos — alimenta a lista de 'Revisar PR' no cockpit."""
        ...

    async def list_open_prs(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        """(número, head_sha, autor) dos PRs abertos — alimenta o POLLING (B) e o auto-merge. O
        head_sha dirige o debounce do poll; o autor deixa pular PR de bot (renovate/dependabot)."""
        ...

    async def checks_failed(self, workspace: str, sha: str) -> Result[bool, Error]:
        """True se algum check-run do commit FALHOU (gatilho check_suite failed) — antecipa o
        disparo do poll sem esperar o debounce."""
        ...

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        """Resumo das checagens de CI que falharam (vazio = tudo verde/sem CI)."""
        ...

    async def pr_merged(self, id: PrId) -> Result[bool, Error]: ...

    async def pr_mergeable_state(self, id: PrId) -> Result[str, Error]:
        """Estado de mergeabilidade do forge (ex.: ``clean`` | ``dirty`` | ``blocked``)."""
        ...

    async def update_pr_branch(self, id: PrId) -> Result[str, Error]: ...

    async def merge_pr(self, id: PrId) -> Result[bool, Error]: ...


class Forge(IssueProvider, PullRequestProvider, Protocol):
    """Code forge que implementa AMBOS os ports (ex.: GitHub) — pr_cycle/correct/revert
    precisam de issue E PR no mesmo objeto."""
