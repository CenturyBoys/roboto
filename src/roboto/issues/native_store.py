"""Camada de armazenamento do backend NATIVO de issues (Trilha P, P2 #448).

O Postgres é a FONTE DA VERDADE operacional das issues nativas
(``research/P-provedores-de-issue.md`` §6). Esta porta (``NativeIssueStore``) expõe as operações pg
que o ``NativeIssueProvider`` consome; a implementação concreta (``PgNativeIssueStore``) espelha o
estilo do ``orchestrator/pg_store.py`` (asyncpg, ``$1`` params, tudo escopado por ``tenant`` — D17),
e o ``InMemoryNativeIssueStore`` (dicts, determinístico) alimenta os testes tier-1 SEM Postgres
real, no mesmo molde do ``InMemoryStore``.

Toda operação falível devolve ``Result`` (D1) — o store não lança exceção para fluxo de controle.
``number`` é serial por ``(tenant, repo)`` (contador transacional ``issue_seq`` no pg; ``dict`` no
InMemory). O grafo de ligação vive em ``issue_edge`` — fonte DIRETA de ``native_issue_links``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result


@dataclass
class NativeIssueRow:
    """Linha crua da tabela ``issue`` (estado nativo no pg), já desnormalizada com labels/assignees.

    O provider traduz isto para o modelo canônico (``Issue``). Mutável de propósito no InMemory (as
    listas são a representação viva do estado); o pg devolve cópias por consulta."""

    tenant: str
    repo: str
    number: int
    title: str
    body: str
    state: str = "open"
    status: str = "backlog"
    url: str = ""
    labels: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)


# aresta nativa do grafo entre issues do MESMO repo: (source, target, kind).
NativeEdge = tuple[int, int, str]


class NativeIssueStore(Protocol):
    """Operações pg que o ``NativeIssueProvider`` precisa. Tudo escopado por ``tenant``."""

    async def create_issue(
        self, tenant: str, repo: str, title: str, body: str, now: datetime
    ) -> Result[NativeIssueRow, Error]:
        """Cria a issue atribuindo o próximo ``number`` serial por ``(tenant, repo)``."""
        ...

    async def get_issue(
        self, tenant: str, repo: str, number: int
    ) -> Result[NativeIssueRow, Error]: ...

    async def update_issue(
        self, tenant: str, repo: str, number: int, *, title: str, body: str, now: datetime
    ) -> Result[None, Error]: ...

    async def set_state(
        self, tenant: str, repo: str, number: int, state: str, now: datetime
    ) -> Result[None, Error]: ...

    async def set_status(
        self, tenant: str, repo: str, number: int, status: str, now: datetime
    ) -> Result[None, Error]: ...

    async def add_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]: ...

    async def remove_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]: ...

    async def list_labels(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]: ...

    async def add_assignee(
        self, tenant: str, repo: str, number: int, login: str
    ) -> Result[None, Error]: ...

    async def add_comment(
        self, tenant: str, repo: str, number: int, author: str, body: str, now: datetime
    ) -> Result[None, Error]: ...

    async def list_comments(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]: ...

    async def list_recent_comments(
        self, tenant: str, repo: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """``(comment_id, issue_number, body)`` recentes — alimenta o gatilho por comentário."""
        ...

    async def list_open_issues(
        self, tenant: str, repo: str, *, limit: int
    ) -> Result[list[NativeIssueRow], Error]: ...

    async def add_edge(
        self, tenant: str, repo: str, source: int, target: int, kind: str
    ) -> Result[None, Error]: ...

    async def list_edges(
        self, tenant: str, repo: str, numbers: list[int]
    ) -> Result[list[NativeEdge], Error]:
        """Arestas cujo ``source`` está em ``numbers`` (ligações a partir das issues dadas)."""
        ...


class PgNativeIssueStore:
    """Implementação Postgres (asyncpg). Schema = ``migrations/0016_native_issues.sql``.

    Construa com um pool asyncpg já aberto (o daemon reusa o pool do ``PostgresStore``)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def create_issue(
        self, tenant: str, repo: str, title: str, body: str, now: datetime
    ) -> Result[NativeIssueRow, Error]:
        async with self._pool.acquire() as conn, conn.transaction():
            # contador serial por (tenant, repo): UPSERT incrementa `next` e devolve o nº alocado,
            # serializado pelo lock de linha do próprio UPSERT (sem race no max()+1).
            number = await conn.fetchval(
                """
                INSERT INTO issue_seq (tenant, repo, next) VALUES ($1, $2, 2)
                ON CONFLICT (tenant, repo) DO UPDATE SET next = issue_seq.next + 1
                RETURNING next - 1
                """,
                tenant, repo,
            )
            await conn.execute(
                """
                INSERT INTO issue (tenant, repo, number, title, body, state, status,
                                   created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, 'open', 'backlog', $6, $6)
                """,
                tenant, repo, number, title, body, now,
            )
        return Ok(
            NativeIssueRow(
                tenant=tenant, repo=repo, number=int(number), title=title, body=body,
                state="open", status="backlog",
            )
        )

    async def get_issue(
        self, tenant: str, repo: str, number: int
    ) -> Result[NativeIssueRow, Error]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT title, body, state, status, url FROM issue "
                "WHERE tenant = $1 AND repo = $2 AND number = $3",
                tenant, repo, number,
            )
            if row is None:
                return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
            labels = await self._labels(conn, tenant, repo, number)
            assignees = await self._assignees(conn, tenant, repo, number)
        return Ok(
            NativeIssueRow(
                tenant=tenant, repo=repo, number=number, title=row["title"], body=row["body"],
                state=row["state"], status=row["status"], url=row["url"],
                labels=labels, assignees=assignees,
            )
        )

    async def update_issue(
        self, tenant: str, repo: str, number: int, *, title: str, body: str, now: datetime
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE issue SET title = $4, body = $5, updated_at = $6 "
                "WHERE tenant = $1 AND repo = $2 AND number = $3",
                tenant, repo, number, title, body, now,
            )
        return Ok(None)

    async def set_state(
        self, tenant: str, repo: str, number: int, state: str, now: datetime
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE issue SET state = $4, updated_at = $5 "
                "WHERE tenant = $1 AND repo = $2 AND number = $3",
                tenant, repo, number, state, now,
            )
        return Ok(None)

    async def set_status(
        self, tenant: str, repo: str, number: int, status: str, now: datetime
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE issue SET status = $4, updated_at = $5 "
                "WHERE tenant = $1 AND repo = $2 AND number = $3",
                tenant, repo, number, status, now,
            )
        return Ok(None)

    async def add_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO issue_label (tenant, repo, number, label) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT DO NOTHING",
                tenant, repo, number, label,
            )
        return Ok(None)

    async def remove_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM issue_label "
                "WHERE tenant = $1 AND repo = $2 AND number = $3 AND label = $4",
                tenant, repo, number, label,
            )
        return Ok(None)

    async def list_labels(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]:
        async with self._pool.acquire() as conn:
            return Ok(await self._labels(conn, tenant, repo, number))

    async def add_assignee(
        self, tenant: str, repo: str, number: int, login: str
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO issue_assignee (tenant, repo, number, login) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT DO NOTHING",
                tenant, repo, number, login,
            )
        return Ok(None)

    async def add_comment(
        self, tenant: str, repo: str, number: int, author: str, body: str, now: datetime
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO issue_comment (tenant, repo, number, author, body, created_at) "
                "VALUES ($1, $2, $3, $4, $5, $6)",
                tenant, repo, number, author, body, now,
            )
        return Ok(None)

    async def list_comments(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT body FROM issue_comment "
                "WHERE tenant = $1 AND repo = $2 AND number = $3 ORDER BY id",
                tenant, repo, number,
            )
        return Ok([r["body"] for r in rows])

    async def list_recent_comments(
        self, tenant: str, repo: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, number, body FROM issue_comment "
                "WHERE tenant = $1 AND repo = $2 ORDER BY id DESC LIMIT 50",
                tenant, repo,
            )
        return Ok([(r["id"], r["number"], r["body"]) for r in rows])

    async def list_open_issues(
        self, tenant: str, repo: str, *, limit: int
    ) -> Result[list[NativeIssueRow], Error]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT number, title, body, state, status, url FROM issue "
                "WHERE tenant = $1 AND repo = $2 AND state = 'open' ORDER BY number LIMIT $3",
                tenant, repo, limit,
            )
            out: list[NativeIssueRow] = []
            for r in rows:
                labels = await self._labels(conn, tenant, repo, r["number"])
                assignees = await self._assignees(conn, tenant, repo, r["number"])
                out.append(
                    NativeIssueRow(
                        tenant=tenant, repo=repo, number=r["number"], title=r["title"],
                        body=r["body"], state=r["state"], status=r["status"], url=r["url"],
                        labels=labels, assignees=assignees,
                    )
                )
        return Ok(out)

    async def add_edge(
        self, tenant: str, repo: str, source: int, target: int, kind: str
    ) -> Result[None, Error]:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO issue_edge (tenant, repo, source, target, kind) "
                "VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
                tenant, repo, source, target, kind,
            )
        return Ok(None)

    async def list_edges(
        self, tenant: str, repo: str, numbers: list[int]
    ) -> Result[list[NativeEdge], Error]:
        if not numbers:
            return Ok([])
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT source, target, kind FROM issue_edge "
                "WHERE tenant = $1 AND repo = $2 AND source = ANY($3::int[]) "
                "ORDER BY source, target, kind",
                tenant, repo, numbers,
            )
        return Ok([(r["source"], r["target"], r["kind"]) for r in rows])

    # --- helpers privados -------------------------------------------------------------------------
    async def _labels(self, conn: Any, tenant: str, repo: str, number: int) -> list[str]:
        rows = await conn.fetch(
            "SELECT label FROM issue_label "
            "WHERE tenant = $1 AND repo = $2 AND number = $3 ORDER BY label",
            tenant, repo, number,
        )
        return [r["label"] for r in rows]

    async def _assignees(self, conn: Any, tenant: str, repo: str, number: int) -> list[str]:
        rows = await conn.fetch(
            "SELECT login FROM issue_assignee "
            "WHERE tenant = $1 AND repo = $2 AND number = $3 ORDER BY login",
            tenant, repo, number,
        )
        return [r["login"] for r in rows]


class InMemoryNativeIssueStore:
    """Store nativo em memória p/ testes tier-1 e MVP local (determinístico, sem Postgres)."""

    def __init__(self) -> None:
        self._issues: dict[tuple[str, str, int], NativeIssueRow] = {}
        self._seq: dict[tuple[str, str], int] = {}  # próximo number por (tenant, repo)
        self._edges: list[tuple[str, str, int, int, str]] = []
        # cada comentário: (id, tenant, repo, number, author, body)
        self._comments: list[tuple[int, str, str, int, str, str]] = []
        self._comment_seq = 0

    async def create_issue(
        self, tenant: str, repo: str, title: str, body: str, now: datetime
    ) -> Result[NativeIssueRow, Error]:
        key = (tenant, repo)
        number = self._seq.get(key, 1)
        self._seq[key] = number + 1
        row = NativeIssueRow(
            tenant=tenant, repo=repo, number=number, title=title, body=body,
            state="open", status="backlog",
        )
        self._issues[(tenant, repo, number)] = row
        return Ok(row)

    def _get(self, tenant: str, repo: str, number: int) -> NativeIssueRow | None:
        return self._issues.get((tenant, repo, number))

    async def get_issue(
        self, tenant: str, repo: str, number: int
    ) -> Result[NativeIssueRow, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        # devolve uma cópia das listas p/ não vazar o estado mutável interno
        return Ok(
            NativeIssueRow(
                tenant=row.tenant, repo=row.repo, number=row.number, title=row.title,
                body=row.body, state=row.state, status=row.status, url=row.url,
                labels=list(row.labels), assignees=list(row.assignees),
            )
        )

    async def update_issue(
        self, tenant: str, repo: str, number: int, *, title: str, body: str, now: datetime
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        row.title = title
        row.body = body
        return Ok(None)

    async def set_state(
        self, tenant: str, repo: str, number: int, state: str, now: datetime
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        row.state = state
        return Ok(None)

    async def set_status(
        self, tenant: str, repo: str, number: int, status: str, now: datetime
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        row.status = status
        return Ok(None)

    async def add_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        if label not in row.labels:
            row.labels.append(label)
            row.labels.sort()
        return Ok(None)

    async def remove_label(
        self, tenant: str, repo: str, number: int, label: str
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        if label in row.labels:
            row.labels.remove(label)
        return Ok(None)

    async def list_labels(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        return Ok(list(row.labels))

    async def add_assignee(
        self, tenant: str, repo: str, number: int, login: str
    ) -> Result[None, Error]:
        row = self._get(tenant, repo, number)
        if row is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        if login not in row.assignees:
            row.assignees.append(login)
        return Ok(None)

    async def add_comment(
        self, tenant: str, repo: str, number: int, author: str, body: str, now: datetime
    ) -> Result[None, Error]:
        if self._get(tenant, repo, number) is None:
            return Err(Error(kind="db", message=f"issue {repo}#{number} não encontrada"))
        self._comment_seq += 1
        self._comments.append((self._comment_seq, tenant, repo, number, author, body))
        return Ok(None)

    async def list_comments(
        self, tenant: str, repo: str, number: int
    ) -> Result[list[str], Error]:
        return Ok(
            [
                body
                for _id, t, r, n, _author, body in self._comments
                if t == tenant and r == repo and n == number
            ]
        )

    async def list_recent_comments(
        self, tenant: str, repo: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        recent = [
            (cid, n, body)
            for cid, t, r, n, _author, body in self._comments
            if t == tenant and r == repo
        ]
        recent.sort(key=lambda c: c[0], reverse=True)
        return Ok(recent[:50])

    async def list_open_issues(
        self, tenant: str, repo: str, *, limit: int
    ) -> Result[list[NativeIssueRow], Error]:
        rows = [
            row
            for (t, r, _n), row in sorted(self._issues.items())
            if t == tenant and r == repo and row.state == "open"
        ]
        return Ok(
            [
                NativeIssueRow(
                    tenant=row.tenant, repo=row.repo, number=row.number, title=row.title,
                    body=row.body, state=row.state, status=row.status, url=row.url,
                    labels=list(row.labels), assignees=list(row.assignees),
                )
                for row in rows[:limit]
            ]
        )

    async def add_edge(
        self, tenant: str, repo: str, source: int, target: int, kind: str
    ) -> Result[None, Error]:
        edge = (tenant, repo, source, target, kind)
        if edge not in self._edges:
            self._edges.append(edge)
        return Ok(None)

    async def list_edges(
        self, tenant: str, repo: str, numbers: list[int]
    ) -> Result[list[NativeEdge], Error]:
        wanted = set(numbers)
        out = [
            (source, target, kind)
            for t, r, source, target, kind in self._edges
            if t == tenant and r == repo and source in wanted
        ]
        out.sort()
        return Ok(out)
