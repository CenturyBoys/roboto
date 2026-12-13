"""Trilha Q (#456) — ``GitlabForge`` (adapter PullRequestProvider) + ``GitlabHttpClient``.

Duas camadas:
1. ``FakeGitlabClient`` (in-memory, 1 MR seedado iid=1 no projeto ``grp/app``) exercita o
   ``GitlabForge`` pela superfície INTEIRA do ``PullRequestProvider`` — verifica o mapeamento MR/
   pipeline → vocabulário do port (PrId por iid, mergeable_state, check_failures via jobs, etc.).
2. ``GitlabHttpClient`` via ``httpx.MockTransport`` — caminho REST concreto SEM rede: confere
   método, path (``:id`` URL-encodado p/ ``grp%2Fapp``), auth, e um erro HTTP → ``Err`` do domínio.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from roboto.issues.gitlab_forge import GitlabForge, GitlabHttpClient, GitlabJson
from roboto.issues.port import PrId, PrRef
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

PROJECT = "grp/app"
TOKEN = "glpat-xxx"


class FakeGitlabClient:
    """Fake in-memory do ``GitlabClient``: 1 MR (iid=1) + grava mutações p/ asserção."""

    def __init__(self) -> None:
        self.mr: dict[str, Any] = {
            "iid": 1, "title": "Feat X", "description": "corpo", "sha": "deadbeef",
            "state": "opened", "draft": True, "detailed_merge_status": "mergeable",
            "web_url": f"https://gitlab.com/{PROJECT}/-/merge_requests/1",
            "author": {"username": "alice"},
            "diff_refs": {
                "base_sha": "base00", "start_sha": "start0", "head_sha": "deadbeef",
            },
        }
        self.notes: list[str] = []
        self.discussions: list[tuple[str, dict[str, Any]]] = []  # (body, position)
        self.labels: list[str] = []
        self.approved = False
        self.merged = False
        self.rebased = False

    async def create_mr(
        self, project: str, *, source_branch: str, target_branch: str,
        title: str, description: str, draft: bool,
    ) -> Result[GitlabJson, Error]:
        self.mr.update(title=title, description=description, draft=draft, state="opened")
        return Ok(dict(self.mr))

    async def get_mr(self, project: str, iid: int) -> Result[GitlabJson, Error]:
        return Ok(dict(self.mr))

    async def get_mr_diffs(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        return Ok([{"old_path": "a.py", "new_path": "a.py", "diff": "@@ -1 +1 @@\n-x\n+y"}])

    async def list_mr_notes(self, project: str, iid: int) -> Result[list[GitlabJson], Error]:
        return Ok([{"body": n, "author": {"username": "bob"}} for n in self.notes])

    async def create_mr_note(
        self, project: str, iid: int, body: str
    ) -> Result[GitlabJson, Error]:
        self.notes.append(body)
        return Ok({"id": len(self.notes), "body": body})

    async def create_mr_discussion(
        self, project: str, iid: int, body: str, position: dict[str, Any]
    ) -> Result[GitlabJson, Error]:
        self.discussions.append((body, dict(position)))
        return Ok({"id": "disc1"})

    async def approve_mr(self, project: str, iid: int) -> Result[None, Error]:
        self.approved = True
        return Ok(None)

    async def update_mr(
        self, project: str, iid: int, *, draft: bool | None = None, add_labels: str | None = None,
    ) -> Result[GitlabJson, Error]:
        if draft is not None:
            self.mr["draft"] = draft
        if add_labels is not None:
            self.labels.append(add_labels)
        return Ok(dict(self.mr))

    async def list_mrs(
        self, project: str, *, state: str = "opened", source_branch: str | None = None,
    ) -> Result[list[GitlabJson], Error]:
        if source_branch is not None and source_branch != "feat/x":
            return Ok([])
        return Ok([dict(self.mr)])

    async def merge_mr(self, project: str, iid: int) -> Result[bool, Error]:
        self.merged = True
        self.mr["state"] = "merged"
        return Ok(True)

    async def rebase_mr(self, project: str, iid: int) -> Result[None, Error]:
        self.rebased = True
        return Ok(None)

    async def latest_pipeline(
        self, project: str, *, sha: str | None = None, ref: str | None = None
    ) -> Result[GitlabJson | None, Error]:
        return Ok({"id": 99, "status": "failed"})

    async def pipeline_jobs(
        self, project: str, pipeline_id: int
    ) -> Result[list[GitlabJson], Error]:
        return Ok(
            [
                {"name": "test:unit", "stage": "test", "status": "failed",
                 "allow_failure": False, "failure_reason": "script_failure"},
                {"name": "lint", "stage": "lint", "status": "failed", "allow_failure": False},
                {"name": "build", "stage": "build", "status": "success"},
            ]
        )


# --- GitlabForge sobre o fake: superfície inteira do PullRequestProvider --------------------------


async def test_open_pr_maps_to_mr_with_iid_pr_id() -> None:
    forge = GitlabForge(FakeGitlabClient())
    result = await forge.open_pr(PROJECT, title="T", body="B", head="feat/x", base="main")
    assert isinstance(result, Ok)
    assert isinstance(result.value, PrRef)
    assert result.value.id == PrId("gitlab", PROJECT, 1)  # number = iid do MR
    assert result.value.url.endswith("/merge_requests/1")
    assert forge.provider == "gitlab"


async def test_get_pr_head_diff_and_comments() -> None:
    client = FakeGitlabClient()
    forge = GitlabForge(client)
    pid = PrId("gitlab", PROJECT, 1)

    got = await forge.get_pr(pid)
    assert isinstance(got, Ok) and got.value == ("Feat X", "corpo")

    head = await forge.get_pr_head(pid)
    assert isinstance(head, Ok) and head.value == "deadbeef"

    diff = await forge.get_pr_diff(pid)
    assert isinstance(diff, Ok) and "a/a.py" in diff.value and "+y" in diff.value

    assert isinstance(await forge.comment_pr(pid, "oi"), Ok)
    comments = await forge.get_pr_comments(pid)
    assert isinstance(comments, Ok) and comments.value == ["oi"]


async def test_submit_review_posts_positional_discussion_and_summary() -> None:
    client = FakeGitlabClient()
    forge = GitlabForge(client)
    pid = PrId("gitlab", PROJECT, 1)
    result = await forge.submit_review(pid, "LGTM", [("a.py", 3, "nit")])
    assert isinstance(result, Ok)
    assert client.approved is True
    # o comentário inline vira uma DISCUSSION posicional (Q4) ancorada no diff via diff_refs.
    assert len(client.discussions) == 1
    body, position = client.discussions[0]
    assert body == "nit"
    assert position["position_type"] == "text"
    assert position["new_path"] == "a.py" and position["new_line"] == 3
    assert position["base_sha"] == "base00" and position["start_sha"] == "start0"
    assert position["head_sha"] == "deadbeef"
    # o corpo do review vira a note-resumo; o inline NÃO é dobrado no corpo (foi posicional).
    assert client.notes == ["LGTM"]


async def test_submit_review_falls_back_to_note_when_outside_diff() -> None:
    class NoDiffRefsClient(FakeGitlabClient):
        async def get_mr(self, project: str, iid: int) -> Result[GitlabJson, Error]:
            mr = dict(self.mr)
            mr.pop("diff_refs", None)  # MR sem diff_refs → inline degrada p/ a note-resumo
            return Ok(mr)

    client = NoDiffRefsClient()
    forge = GitlabForge(client)
    pid = PrId("gitlab", PROJECT, 1)
    result = await forge.submit_review(pid, "veja isso", [("a.py", 9, "nit")])
    assert isinstance(result, Ok)
    assert client.discussions == []  # nenhuma discussion posicional (sem diff_refs)
    assert "a.py:9" in client.notes[0] and "veja isso" in client.notes[0]


async def test_label_ready_merge_rebase_and_mergeable_state() -> None:
    client = FakeGitlabClient()
    forge = GitlabForge(client)
    pid = PrId("gitlab", PROJECT, 1)

    assert isinstance(await forge.add_pr_label(pid, "roboto"), Ok)
    assert client.labels == ["roboto"]

    assert isinstance(await forge.mark_pr_ready(pid), Ok)
    assert client.mr["draft"] is False

    state = await forge.pr_mergeable_state(pid)
    assert isinstance(state, Ok) and state.value == "clean"  # "mergeable" → clean

    upd = await forge.update_pr_branch(pid)
    # vocabulário alinhado ao adapter GitHub que o automerge consome (updated/conflict).
    assert isinstance(upd, Ok) and upd.value == "updated" and client.rebased is True

    merged = await forge.merge_pr(pid)
    assert isinstance(merged, Ok) and merged.value is True
    pr_merged = await forge.pr_merged(pid)
    assert isinstance(pr_merged, Ok) and pr_merged.value is True


async def test_mergeable_state_dirty_and_blocked() -> None:
    client = FakeGitlabClient()
    forge = GitlabForge(client)
    pid = PrId("gitlab", PROJECT, 1)
    client.mr["detailed_merge_status"] = "conflict"
    assert (await forge.pr_mergeable_state(pid)).value == "dirty"  # type: ignore[union-attr]
    client.mr["detailed_merge_status"] = "ci_still_running"
    assert (await forge.pr_mergeable_state(pid)).value == "blocked"  # type: ignore[union-attr]


async def test_list_open_prs_and_find_open_pr() -> None:
    forge = GitlabForge(FakeGitlabClient())
    titled = await forge.list_open_prs_titled(PROJECT)
    assert isinstance(titled, Ok) and titled.value == [(1, "Feat X", "alice")]
    listed = await forge.list_open_prs(PROJECT)
    assert isinstance(listed, Ok) and listed.value == [(1, "deadbeef", "alice")]

    found = await forge.find_open_pr(PROJECT, "feat/x")
    assert isinstance(found, Ok) and found.value == PrId("gitlab", PROJECT, 1)
    missing = await forge.find_open_pr(PROJECT, "outra")
    assert isinstance(missing, Ok) and missing.value is None


async def test_check_failures_from_latest_pipeline_jobs() -> None:
    forge = GitlabForge(FakeGitlabClient())
    pid = PrId("gitlab", PROJECT, 1)
    failures = await forge.check_failures(pid)
    assert isinstance(failures, Ok)
    # o resumo nomeia o job + stage + failure_reason (alimenta a correção com o erro real).
    assert "test:unit [test]: script_failure" in failures.value
    assert "lint [lint]" in failures.value
    assert "build" not in failures.value  # job success não entra
    checked = await forge.checks_failed(PROJECT, "deadbeef")
    assert isinstance(checked, Ok) and checked.value is True


async def test_check_failures_green_when_no_failed_jobs() -> None:
    class GreenClient(FakeGitlabClient):
        async def latest_pipeline(
            self, project: str, *, sha: str | None = None, ref: str | None = None
        ) -> Result[GitlabJson | None, Error]:
            return Ok({"id": 99, "status": "success"})

        async def pipeline_jobs(
            self, project: str, pipeline_id: int
        ) -> Result[list[GitlabJson], Error]:
            return Ok([{"name": "test", "stage": "test", "status": "success"}])

    forge = GitlabForge(GreenClient())
    assert (await forge.check_failures(PrId("gitlab", PROJECT, 1))).value == ""  # type: ignore[union-attr]
    assert (await forge.checks_failed(PROJECT, "deadbeef")).value is False  # type: ignore[union-attr]


async def test_allow_failure_job_does_not_count_as_failure() -> None:
    class AllowFailureClient(FakeGitlabClient):
        async def latest_pipeline(
            self, project: str, *, sha: str | None = None, ref: str | None = None
        ) -> Result[GitlabJson | None, Error]:
            # pipeline NÃO falhou (status success): só um job não-bloqueante falhou.
            return Ok({"id": 99, "status": "success"})

        async def pipeline_jobs(
            self, project: str, pipeline_id: int
        ) -> Result[list[GitlabJson], Error]:
            return Ok(
                [
                    {"name": "flaky", "stage": "test", "status": "failed",
                     "allow_failure": True, "failure_reason": "script_failure"},
                    {"name": "test", "stage": "test", "status": "success"},
                ]
            )

    forge = GitlabForge(AllowFailureClient())
    # job allow_failure=true falho é não-bloqueante → NÃO conta como falha (como check não-exigido).
    assert (await forge.checks_failed(PROJECT, "deadbeef")).value is False  # type: ignore[union-attr]
    assert (await forge.check_failures(PrId("gitlab", PROJECT, 1))).value == ""  # type: ignore[union-attr]


async def test_no_pipeline_for_sha_is_not_failed() -> None:
    class NoPipelineClient(FakeGitlabClient):
        async def latest_pipeline(
            self, project: str, *, sha: str | None = None, ref: str | None = None
        ) -> Result[GitlabJson | None, Error]:
            return Ok(None)

    forge = GitlabForge(NoPipelineClient())
    assert (await forge.checks_failed(PROJECT, "nope")).value is False  # type: ignore[union-attr]
    assert (await forge.check_failures(PrId("gitlab", PROJECT, 1))).value == ""  # type: ignore[union-attr]


async def test_update_pr_branch_conflict_maps_to_conflict_token() -> None:
    class ConflictClient(FakeGitlabClient):
        async def rebase_mr(self, project: str, iid: int) -> Result[None, Error]:
            return Err(Error("gitlab", "rebase_mr grp/app!1: HTTP 409"))

    forge = GitlabForge(ConflictClient())
    upd = await forge.update_pr_branch(PrId("gitlab", PROJECT, 1))
    assert isinstance(upd, Ok) and upd.value == "conflict"


async def test_err_from_client_propagates_as_value() -> None:
    class BrokenClient(FakeGitlabClient):
        async def get_mr(self, project: str, iid: int) -> Result[GitlabJson, Error]:
            return Err(Error("gitlab", "boom"))

    forge = GitlabForge(BrokenClient())
    result = await forge.get_pr(PrId("gitlab", PROJECT, 1))
    assert isinstance(result, Err) and result.error.message == "boom"


# --- GitlabHttpClient via MockTransport: caminho REST concreto, sem rede --------------------------


async def test_http_create_mr_sends_private_token_and_encoded_path() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        # o path `grp/app` é URL-encodado → grp%2Fapp (exigência do :id por-path do GitLab). O httpx
        # DECODA `.path`; o encode preservado só aparece no `raw_path` (bytes) → afirmamos nele.
        assert b"/api/v4/projects/grp%2Fapp/merge_requests" in request.url.raw_path
        assert request.headers["PRIVATE-TOKEN"] == TOKEN
        return httpx.Response(201, json={"iid": 7, "web_url": "https://gl/mr/7"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, client=http)
        result = await client.create_mr(
            PROJECT, source_branch="feat/x", target_branch="main",
            title="T", description="B", draft=False,
        )
        assert isinstance(result, Ok) and result.value["iid"] == 7
    finally:
        await http.aclose()


async def test_http_get_mr_and_bearer_auth() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert b"/api/v4/projects/grp%2Fapp/merge_requests/1" in request.url.raw_path
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(200, json={"iid": 1, "title": "Feat", "sha": "abc"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, bearer=True, client=http)
        result = await client.get_mr(PROJECT, 1)
        assert isinstance(result, Ok) and result.value["sha"] == "abc"
    finally:
        await http.aclose()


async def test_http_note_pipeline_and_merge() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/notes"):
            return httpx.Response(201, json={"id": 1, "body": "oi"})
        if path.endswith("/pipelines"):
            # filtro por sha vai na query; devolve o pipeline mais recente (1º da lista).
            assert request.url.params.get("sha") == "abc"
            return httpx.Response(200, json=[{"id": 99, "status": "failed"}])
        if path.endswith("/jobs"):
            return httpx.Response(
                200, json=[{"name": "test", "stage": "test", "status": "failed"}]
            )
        if path.endswith("/merge"):
            assert request.method == "PUT"
            return httpx.Response(200, json={"state": "merged"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, client=http)
        assert isinstance(await client.create_mr_note(PROJECT, 1, "oi"), Ok)
        pipe = await client.latest_pipeline(PROJECT, sha="abc")
        assert isinstance(pipe, Ok) and pipe.value is not None and pipe.value["id"] == 99
        jobs = await client.pipeline_jobs(PROJECT, 99)
        assert isinstance(jobs, Ok) and len(jobs.value) == 1 and jobs.value[0]["name"] == "test"
        merged = await client.merge_mr(PROJECT, 1)
        assert isinstance(merged, Ok) and merged.value is True
    finally:
        await http.aclose()


async def test_http_pipeline_jobs_paginates_two_pages() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        per_page = int(request.url.params.get("per_page") or "0")
        if page == "1":  # página cheia (per_page itens) → há mais
            return httpx.Response(
                200, json=[{"name": f"j{i}", "status": "success"} for i in range(per_page)]
            )
        if page == "2":  # página incompleta → acabou
            return httpx.Response(200, json=[{"name": "last", "status": "failed"}])
        return httpx.Response(200, json=[])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, client=http)
        jobs = await client.pipeline_jobs(PROJECT, 99)
        assert isinstance(jobs, Ok)
        names = [j["name"] for j in jobs.value]
        assert "last" in names and len(jobs.value) == 101  # 100 (p1) + 1 (p2)
    finally:
        await http.aclose()


async def test_http_create_mr_discussion_posts_position() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith("/merge_requests/1/discussions")
        captured.update(json.loads(request.content))
        return httpx.Response(201, json={"id": "disc1"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, client=http)
        position = {
            "position_type": "text", "base_sha": "b", "start_sha": "s", "head_sha": "h",
            "new_path": "a.py", "new_line": 3,
        }
        result = await client.create_mr_discussion(PROJECT, 1, "nit", position)
        assert isinstance(result, Ok)
        assert captured["body"] == "nit"
        assert captured["position"]["new_path"] == "a.py"
        assert captured["position"]["new_line"] == 3
    finally:
        await http.aclose()


async def test_http_error_status_maps_to_err() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "404 Not found"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = GitlabHttpClient(TOKEN, client=http)
        result = await client.get_mr(PROJECT, 999)
        assert isinstance(result, Err)
        assert result.error.kind == "gitlab" and "404" in result.error.message
    finally:
        await http.aclose()
