"""Adapter do GitLab para o port ``PullRequestProvider`` (Trilha Q — forge-agnóstico, #456).

Este é o SEAM (keystone): o *code forge* (onde vivem PR/CI/git) deixa de ser necessariamente o
GitHub. O ``GitlabForge`` implementa SÓ ``PullRequestProvider`` (não ``IssueProvider``) — issue e PR
são ports ortogonais (§8.7): a issue segue escolhida pelo ``ROBOTO_ISSUE_PROVIDER`` e o forge pelo
``ROBOTO_FORGE``. Pelo ``CompositeForge`` da fábrica, dá p/ ter issue no GitHub/Jira e PR no GitLab.

Vocabulário: o "pull request" do GitHub é o **merge request (MR)** do GitLab. O mapeamento do port:

- ``PrId.workspace`` = o **projeto** do GitLab — ``group/project`` (path, URL-encodado como ``id``)
  ou o id numérico; ``PrId.number`` = o **iid** do MR (numeração por-projeto, visível na UI).
- ``open_pr`` → ``POST /projects/:id/merge_requests`` (``source_branch``/``target_branch``/
  ``title``/``description``/``draft``). ``get_pr`` → ``GET .../merge_requests/:iid`` (título+descr).
- ``get_pr_diff`` → ``GET .../merge_requests/:iid/diffs`` (lista de diffs por-arquivo, remontada em
  um unified diff textual). ``get_pr_head`` → o ``sha`` do MR (head do source_branch).
- ``comment_pr``/``get_pr_comments`` → **notes** do MR (``.../notes``). ``submit_review`` posta o
  corpo como UMA note e, best-effort, aprova via ``POST .../approve`` (os comentários inline viram
  linhas no corpo — o GitLab usa *discussions* posicionais, fora do escopo deste seam; TODO(Q4)).
- ``add_pr_label`` → ``PUT .../merge_requests/:iid`` com ``add_labels`` (append; não apaga o resto).
- ``mark_pr_ready`` → ``PUT .../merge_requests/:iid`` com ``draft=false`` (tira o rascunho).
- ``find_open_pr`` → ``GET .../merge_requests?state=opened&source_branch=<branch>`` (1º match).
- ``list_open_prs_titled``/``list_open_prs`` → ``GET .../merge_requests?state=opened`` (iid+título+
  autor; e iid+sha+autor p/ o poll/auto-merge).
- ``pr_merged`` → ``state == "merged"``. ``pr_mergeable_state`` → ``detailed_merge_status`` (ou o
  ``merge_status`` legado), traduzido p/ o vocabulário do host (``clean``/``dirty``/``blocked``).
- ``check_failures``/``checks_failed`` → o pipeline mais recente do sha/ref: lista os **jobs** que
  falharam (``GET .../pipelines/:id/jobs?scope[]=failed``) — o CI do GitLab é pipeline+jobs, não
  check-runs. ``update_pr_branch`` → ``PUT .../merge_requests/:iid/rebase`` (o mais próximo do
  "update branch" do GitHub; TODO(Q4): confirmar semântica de fast-forward vs. merge).
- ``merge_pr`` → ``PUT .../merge_requests/:iid/merge``.

Padrão da casa: erro é VALOR (``Result``); o adapter NUNCA lança p/ fluxo de controle — se o client
devolve ``Err``, repassa; senão, remonta o ``Ok`` no vocabulário do port. O cliente HTTP real
(``GitlabHttpClient``) é injetável e testado via ``httpx.MockTransport`` (sem rede no tier-1). A
fiação REAL das credenciais (token/host no boot) é a Q5 (#460) — aqui basta o client existir.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol, cast
from urllib.parse import quote

import httpx

from roboto.issues._http import SleepFn, request_with_retry
from roboto.issues.port import PrId, PrRef, ReviewComment
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# JSON cru de um MR/note/pipeline/job — o adapter lê só os campos que precisa (robusto a nulos).
GitlabJson = Mapping[str, Any]

# ``detailed_merge_status`` do GitLab → vocabulário de mergeabilidade do host (clean|dirty|blocked).
# O host trata ``clean`` como "pode mergear"; qualquer outra coisa barra o auto-merge (conservador).
# "mergeable" é o estado verde do GitLab 16+; o ``merge_status`` legado usa "can_be_merged".
_CLEAN_STATES: frozenset[str] = frozenset({"mergeable", "can_be_merged"})
# conflito de branch → "dirty" (precisa rebase/resolver); o resto desconhecido → "blocked"
# (regra de CI, aprovação pendente, discussão aberta etc.) — conservador, não auto-mergeia.
_DIRTY_STATES: frozenset[str] = frozenset(
    {"broken_status", "cannot_be_merged", "conflict", "need_rebase"}
)


class GitlabClient(Protocol):
    """Métodos ESTRUTURAIS do GitLab REST API v4 que o ``GitlabForge`` consome. ``project`` é o
    ``group/project`` (path) ou id numérico; ``iid`` é o número por-projeto do MR. Toda op falível
    devolve ``Result`` (D1) — o client real mapeia ``httpx.HTTPError`` → ``Err``, nunca lança."""

    async def create_mr(
        self,
        project: str,
        *,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        draft: bool,
    ) -> Result[GitlabJson, Error]:
        """``POST /projects/:id/merge_requests`` → o MR criado (com ``iid`` e ``web_url``)."""
        ...

    async def get_mr(self, project: str, iid: int) -> Result[GitlabJson, Error]:
        """``GET /projects/:id/merge_requests/:iid`` → o MR (título, descrição, sha, state, …)."""
        ...

    async def get_mr_diffs(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        """``GET /projects/:id/merge_requests/:iid/diffs`` → lista de diffs por-arquivo."""
        ...

    async def list_mr_notes(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        """``GET /projects/:id/merge_requests/:iid/notes`` → notes (comentários) do MR."""
        ...

    async def create_mr_note(
        self, project: str, iid: int, body: str
    ) -> Result[GitlabJson, Error]:
        """``POST /projects/:id/merge_requests/:iid/notes`` (body) → a note criada."""
        ...

    async def approve_mr(self, project: str, iid: int) -> Result[None, Error]:
        """``POST /projects/:id/merge_requests/:iid/approve`` — best-effort (approvals podem estar
        desligados no projeto; o caller não barra o review por causa disto)."""
        ...

    async def update_mr(
        self,
        project: str,
        iid: int,
        *,
        draft: bool | None = None,
        add_labels: str | None = None,
    ) -> Result[GitlabJson, Error]:
        """``PUT /projects/:id/merge_requests/:iid`` — só os campos dados (toggle draft, add_labels
        append). Omitidos = ``None`` → não vão no corpo (não mexe no resto do MR)."""
        ...

    async def list_mrs(
        self,
        project: str,
        *,
        state: str = "opened",
        source_branch: str | None = None,
    ) -> Result[list[GitlabJson], Error]:
        """``GET /projects/:id/merge_requests?state=...&source_branch=...`` → MRs do filtro."""
        ...

    async def merge_mr(self, project: str, iid: int) -> Result[bool, Error]:
        """``PUT /projects/:id/merge_requests/:iid/merge`` → True se mergeou (state=merged)."""
        ...

    async def rebase_mr(self, project: str, iid: int) -> Result[None, Error]:
        """``PUT /projects/:id/merge_requests/:iid/rebase`` — o mais próximo de "update branch"."""
        ...

    async def latest_pipeline(
        self, project: str, *, sha: str | None = None, ref: str | None = None
    ) -> Result[GitlabJson | None, Error]:
        """``GET /projects/:id/pipelines?sha=|ref=`` → o pipeline MAIS RECENTE (1º da lista, que o
        GitLab ordena por id desc), ou ``None`` se não há pipeline p/ o sha/ref."""
        ...

    async def failed_jobs(self, project: str, pipeline_id: int) -> Result[list[str], Error]:
        """``GET /projects/:id/pipelines/:pid/jobs?scope[]=failed`` → nomes dos jobs que falharam.
        """
        ...


def _str(data: GitlabJson, key: str) -> str:
    """Campo string de um JSON cru (robusto a ausente/nulo/tipo errado → "")."""
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _author_username(data: GitlabJson) -> str:
    """``author.username`` de um MR/note (robusto a nulos) — o host usa p/ pular bots no poll."""
    author = data.get("author")
    return _str(author, "username") if isinstance(author, Mapping) else ""


def _mergeable_state(data: GitlabJson) -> str:
    """``detailed_merge_status`` (GitLab 16+) ou o ``merge_status`` legado → clean|dirty|blocked no
    vocabulário do host. Desconhecido → blocked (conservador: não libera auto-merge sem certeza)."""
    status = _str(data, "detailed_merge_status") or _str(data, "merge_status")
    if status in _CLEAN_STATES:
        return "clean"
    if status in _DIRTY_STATES:
        return "dirty"
    return "blocked"


class GitlabForge:
    """Implementa ``PullRequestProvider`` (SÓ PR/CI; NÃO issues) sobre o GitLab (Trilha Q). Embrulha
    um ``GitlabClient`` estrutural — mapeia cada método do port à semântica de MR/pipeline do GitLab
    (ver o docstring do módulo). ``workspace`` é o projeto ``group/project``; o number é o iid."""

    def __init__(self, client: GitlabClient) -> None:
        self._client = client

    @property
    def provider(self) -> str:
        return "gitlab"

    async def open_pr(
        self, workspace: str, *, title: str, body: str, head: str,
        base: str = "main", draft: bool = False,
    ) -> Result[PrRef, Error]:
        result = await self._client.create_mr(
            workspace, source_branch=head, target_branch=base,
            title=title, description=body, draft=draft,
        )
        if isinstance(result, Err):
            return result
        mr = result.value
        iid = int(mr.get("iid") or 0)
        return Ok(PrRef(id=PrId("gitlab", workspace, iid), url=_str(mr, "web_url")))

    async def get_pr(self, id: PrId) -> Result[tuple[str, str], Error]:
        result = await self._client.get_mr(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        mr = result.value
        return Ok((_str(mr, "title"), _str(mr, "description")))

    async def get_pr_diff(self, id: PrId) -> Result[str, Error]:
        result = await self._client.get_mr_diffs(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        # remonta um unified diff textual a partir dos diffs por-arquivo do GitLab (cada entrada tem
        # old_path/new_path/diff). O host consome o diff como texto (review/juiz), não estruturado.
        chunks: list[str] = []
        for entry in result.value:
            old_path = _str(entry, "old_path")
            new_path = _str(entry, "new_path")
            diff = _str(entry, "diff")
            chunks.append(f"--- a/{old_path}\n+++ b/{new_path}\n{diff}")
        return Ok("\n".join(chunks))

    async def get_pr_head(self, id: PrId) -> Result[str, Error]:
        result = await self._client.get_mr(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok(_str(result.value, "sha"))

    async def comment_pr(self, id: PrId, body: str) -> Result[None, Error]:
        result = await self._client.create_mr_note(id.workspace, id.number, body)
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def get_pr_comments(self, id: PrId) -> Result[list[str], Error]:
        result = await self._client.list_mr_notes(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok([_str(note, "body") for note in result.value])

    async def submit_review(
        self, id: PrId, body: str, comments: list[ReviewComment]
    ) -> Result[None, Error]:
        # o GitLab não tem o "review" atômico (corpo + N comentários inline) do GitHub: comentários
        # posicionais exigem *discussions* com posição (base/head/path/line), fora do escopo deste
        # seam. TODO(Q4 #459): discussions posicionais. Aqui: dobramos os comentários inline em
        # linhas do corpo e postamos como UMA note; depois aprovamos (best-effort).
        full_body = body
        if comments:
            lines = "\n".join(f"- `{path}:{line}` — {text}" for path, line, text in comments)
            full_body = f"{body}\n\n{lines}" if body else lines
        note = await self._client.create_mr_note(id.workspace, id.number, full_body)
        if isinstance(note, Err):
            return note
        # aprovação é best-effort: approvals podem estar desligados no projeto → não barra o review.
        await self._client.approve_mr(id.workspace, id.number)
        return Ok(None)

    async def add_pr_label(self, id: PrId, label: str) -> Result[None, Error]:
        result = await self._client.update_mr(id.workspace, id.number, add_labels=label)
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def mark_pr_ready(self, id: PrId) -> Result[None, Error]:
        result = await self._client.update_mr(id.workspace, id.number, draft=False)
        if isinstance(result, Err):
            return result
        return Ok(None)

    async def find_open_pr(
        self, workspace: str, head_branch: str
    ) -> Result[PrId | None, Error]:
        result = await self._client.list_mrs(
            workspace, state="opened", source_branch=head_branch
        )
        if isinstance(result, Err):
            return result
        mrs = result.value
        if not mrs:
            return Ok(None)
        return Ok(PrId("gitlab", workspace, int(mrs[0].get("iid") or 0)))

    async def list_open_prs_titled(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        result = await self._client.list_mrs(workspace, state="opened")
        if isinstance(result, Err):
            return result
        return Ok(
            [
                (int(mr.get("iid") or 0), _str(mr, "title"), _author_username(mr))
                for mr in result.value
            ]
        )

    async def list_open_prs(
        self, workspace: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        result = await self._client.list_mrs(workspace, state="opened")
        if isinstance(result, Err):
            return result
        return Ok(
            [
                (int(mr.get("iid") or 0), _str(mr, "sha"), _author_username(mr))
                for mr in result.value
            ]
        )

    async def checks_failed(self, workspace: str, sha: str) -> Result[bool, Error]:
        failures = await self._failed_jobs_for(workspace, sha=sha)
        if isinstance(failures, Err):
            return failures
        return Ok(bool(failures.value))

    async def check_failures(self, id: PrId) -> Result[str, Error]:
        # precisamos do sha head do MR p/ achar o pipeline certo (CI roda no source_branch).
        mr = await self._client.get_mr(id.workspace, id.number)
        if isinstance(mr, Err):
            return mr
        sha = _str(mr.value, "sha")
        if not sha:
            return Ok("")  # sem head conhecido → sem CI p/ reportar (degrada gracioso)
        failures = await self._failed_jobs_for(id.workspace, sha=sha)
        if isinstance(failures, Err):
            return failures
        names = failures.value
        return Ok("" if not names else "jobs falharam: " + ", ".join(names))

    async def _failed_jobs_for(
        self, project: str, *, sha: str
    ) -> Result[list[str], Error]:
        """Jobs falhos do pipeline MAIS RECENTE do ``sha`` (vazio = verde ou sem pipeline)."""
        pipeline = await self._client.latest_pipeline(project, sha=sha)
        if isinstance(pipeline, Err):
            return pipeline
        if pipeline.value is None:
            return Ok([])  # nenhum pipeline p/ o sha → tratamos como "sem CI" (não falhou)
        pid = int(pipeline.value.get("id") or 0)
        return await self._client.failed_jobs(project, pid)

    async def pr_merged(self, id: PrId) -> Result[bool, Error]:
        result = await self._client.get_mr(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok(_str(result.value, "state") == "merged")

    async def pr_mergeable_state(self, id: PrId) -> Result[str, Error]:
        result = await self._client.get_mr(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok(_mergeable_state(result.value))

    async def update_pr_branch(self, id: PrId) -> Result[str, Error]:
        # GitHub "update branch" mescla a base no head; o mais próximo no GitLab é o rebase do MR.
        # TODO(Q4 #459): validar se o host espera fast-forward vs. merge-commit aqui.
        result = await self._client.rebase_mr(id.workspace, id.number)
        if isinstance(result, Err):
            return result
        return Ok("rebased")

    async def merge_pr(self, id: PrId) -> Result[bool, Error]:
        return await self._client.merge_mr(id.workspace, id.number)


class GitlabHttpClient:
    """Client HTTP concreto do GitLab REST API v4 (satisfaz ``GitlabClient``). ``host`` é a base do
    GitLab (default ``https://gitlab.com``); o prefixo ``/api/v4`` é cravado aqui. Auth por
    ``PRIVATE-TOKEN`` (PAT/project token) ou ``Authorization: Bearer`` (OAuth) — o header é
    escolhido por ``bearer``. ``client`` injetável p/ teste (reusa); sem ele, abre/fecha um
    ``httpx.AsyncClient`` por chamada (padrão ``owns`` do ``GithubAppClient``). Reusa o retry
    429/5xx de ``_http`` (RNF7).

    A fiação REAL das credenciais (token/host vindos do boot/config) é a Q5 (#460); aqui o client só
    precisa existir e ser exercitável via ``httpx.MockTransport``.
    """

    def __init__(
        self,
        token: str,
        *,
        host: str = "https://gitlab.com",
        bearer: bool = False,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self._base = f"{host.rstrip('/')}/api/v4"
        self._headers = (
            {"Authorization": f"Bearer {token}"} if bearer else {"PRIVATE-TOKEN": token}
        )
        self._client = client
        self._timeout = timeout
        self._sleep = sleep

    def _project(self, project: str) -> str:
        """Segmento ``:id`` da URL: o path ``group/project`` é URL-encodado (``%2F``); id numérico
        passa intacto. ``safe=""`` encoda também a ``/`` (exigência do GitLab p/ id por-path)."""
        return quote(str(project), safe="")

    def _url(self, path: str) -> str:
        return f"{self._base}{path}"

    async def _send(
        self, do_request: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]], where: str
    ) -> Result[httpx.Response, Error]:
        """Executa a request com retry 429/5xx e materializa erro como VALOR (``Err``), nunca lança
        p/ fluxo. Em erro de status/rede devolve ``Err("gitlab", ...)``; sucesso → ``Ok(resp)``."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            resp = await request_with_retry(lambda: do_request(client), sleep=self._sleep)
            resp.raise_for_status()
            return Ok(resp)
        except httpx.HTTPStatusError as exc:
            return Err(Error("gitlab", f"{where}: HTTP {exc.response.status_code}"))
        except httpx.HTTPError as exc:
            return Err(Error("gitlab", f"{where}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    @staticmethod
    def _json_obj(resp: httpx.Response) -> GitlabJson:
        data = resp.json()
        return cast(GitlabJson, data) if isinstance(data, Mapping) else {}

    @staticmethod
    def _json_list(resp: httpx.Response) -> list[GitlabJson]:
        data = resp.json()
        if not isinstance(data, list):
            return []
        return [cast(GitlabJson, item) for item in data if isinstance(item, Mapping)]

    async def create_mr(
        self, project: str, *, source_branch: str, target_branch: str,
        title: str, description: str, draft: bool,
    ) -> Result[GitlabJson, Error]:
        body = {
            "source_branch": source_branch, "target_branch": target_branch,
            "title": title, "description": description, "draft": draft,
        }
        resp = await self._send(
            lambda c: c.post(
                self._url(f"/projects/{self._project(project)}/merge_requests"),
                headers=self._headers, json=body,
            ),
            f"create_mr {project}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_obj(resp.value))

    async def get_mr(self, project: str, iid: int) -> Result[GitlabJson, Error]:
        resp = await self._send(
            lambda c: c.get(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}"),
                headers=self._headers,
            ),
            f"get_mr {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_obj(resp.value))

    async def get_mr_diffs(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        resp = await self._send(
            lambda c: c.get(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/diffs"),
                headers=self._headers,
            ),
            f"get_mr_diffs {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_list(resp.value))

    async def list_mr_notes(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        resp = await self._send(
            lambda c: c.get(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/notes"),
                headers=self._headers,
            ),
            f"list_mr_notes {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_list(resp.value))

    async def create_mr_note(
        self, project: str, iid: int, body: str
    ) -> Result[GitlabJson, Error]:
        resp = await self._send(
            lambda c: c.post(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/notes"),
                headers=self._headers, json={"body": body},
            ),
            f"create_mr_note {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_obj(resp.value))

    async def approve_mr(self, project: str, iid: int) -> Result[None, Error]:
        resp = await self._send(
            lambda c: c.post(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/approve"),
                headers=self._headers,
            ),
            f"approve_mr {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(None)

    async def update_mr(
        self, project: str, iid: int, *, draft: bool | None = None, add_labels: str | None = None,
    ) -> Result[GitlabJson, Error]:
        body: dict[str, Any] = {}
        if draft is not None:
            body["draft"] = draft
        if add_labels is not None:
            body["add_labels"] = add_labels
        resp = await self._send(
            lambda c: c.put(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}"),
                headers=self._headers, json=body,
            ),
            f"update_mr {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_obj(resp.value))

    async def list_mrs(
        self, project: str, *, state: str = "opened", source_branch: str | None = None,
    ) -> Result[list[GitlabJson], Error]:
        params: dict[str, str] = {"state": state}
        if source_branch is not None:
            params["source_branch"] = source_branch
        resp = await self._send(
            lambda c: c.get(
                self._url(f"/projects/{self._project(project)}/merge_requests"),
                headers=self._headers, params=params,
            ),
            f"list_mrs {project}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_list(resp.value))

    async def merge_mr(self, project: str, iid: int) -> Result[bool, Error]:
        resp = await self._send(
            lambda c: c.put(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/merge"),
                headers=self._headers,
            ),
            f"merge_mr {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(self._json_obj(resp.value).get("state") == "merged")

    async def rebase_mr(self, project: str, iid: int) -> Result[None, Error]:
        resp = await self._send(
            lambda c: c.put(
                self._url(f"/projects/{self._project(project)}/merge_requests/{iid}/rebase"),
                headers=self._headers,
            ),
            f"rebase_mr {project}!{iid}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok(None)

    async def latest_pipeline(
        self, project: str, *, sha: str | None = None, ref: str | None = None
    ) -> Result[GitlabJson | None, Error]:
        params: dict[str, str] = {}
        if sha is not None:
            params["sha"] = sha
        if ref is not None:
            params["ref"] = ref
        resp = await self._send(
            lambda c: c.get(
                self._url(f"/projects/{self._project(project)}/pipelines"),
                headers=self._headers, params=params,
            ),
            f"latest_pipeline {project}",
        )
        if isinstance(resp, Err):
            return resp
        pipelines = self._json_list(resp.value)
        # o GitLab ordena pipelines por id desc → o 1º é o mais recente.
        return Ok(pipelines[0] if pipelines else None)

    async def failed_jobs(self, project: str, pipeline_id: int) -> Result[list[str], Error]:
        resp = await self._send(
            lambda c: c.get(
                self._url(
                    f"/projects/{self._project(project)}/pipelines/{pipeline_id}/jobs"
                ),
                headers=self._headers, params={"scope[]": "failed"},
            ),
            f"failed_jobs {project}#{pipeline_id}",
        )
        if isinstance(resp, Err):
            return resp
        return Ok([_str(job, "name") for job in self._json_list(resp.value)])
