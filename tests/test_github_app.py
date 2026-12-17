"""GitHub App client — caminho REST de criar issue via httpx.MockTransport (token injetado)."""

from __future__ import annotations

import httpx

from roboto.github.app import GithubAppClient, salient_ci_error
from roboto.result import Err, Ok


async def test_create_issue_parses_ref() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/issues")
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(
            201, json={"number": 142, "html_url": "https://github.com/acme/app/issues/142"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.create_issue("acme/app", "Título", "Corpo")
        assert isinstance(result, Ok)
        assert result.value.number == 142
        assert result.value.url.endswith("/issues/142")
        assert result.value.repo == "acme/app"
    finally:
        await client.aclose()


async def test_open_pr_parses_ref() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/pulls")
        return httpx.Response(
            201, json={"number": 7, "html_url": "https://github.com/acme/app/pull/7"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.open_pr(
            "acme/app", title="feat: x", body="b", head="feat/x", base="develop"
        )
        assert isinstance(result, Ok)
        assert result.value.number == 7
        assert result.value.url.endswith("/pull/7")
    finally:
        await client.aclose()


async def test_get_pr_diff_returns_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/pulls/7")
        assert "diff" in request.headers["Accept"]
        return httpx.Response(200, text="diff --git a/x b/x\n+linha")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.get_pr_diff("acme/app", 7)
        assert isinstance(result, Ok)
        assert "diff --git" in result.value
    finally:
        await client.aclose()


async def test_get_issue_returns_title_body_author() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/issues/7")
        return httpx.Response(
            200,
            json={"title": "feat: x", "body": "corpo da issue", "user": {"login": "alice"}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.get_issue("acme/app", 7)
        assert isinstance(result, Ok)
        assert result.value == ("feat: x", "corpo da issue", "alice")  # inclui o autor (#455)
    finally:
        await client.aclose()


async def test_find_open_pr_returns_number_or_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/pulls")
        assert request.url.params["head"] == "acme:feat/x"
        return httpx.Response(200, json=[{"number": 7}])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        found = await gh.find_open_pr("acme/app", "feat/x")
        assert isinstance(found, Ok)
        assert found.value == 7
    finally:
        await client.aclose()

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(empty))
    try:
        gh2 = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client2, token="tok"
        )
        found2 = await gh2.find_open_pr("acme/app", "feat/x")
        assert isinstance(found2, Ok)
        assert found2.value is None
    finally:
        await client2.aclose()


async def test_comment_pr_ok() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/repos/acme/app/issues/7/comments")
        return httpx.Response(201, json={"id": 1})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.comment_pr("acme/app", 7, "revisão: ok")
        assert isinstance(result, Ok)
    finally:
        await client.aclose()


async def test_create_issue_http_error_is_err() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "Validation Failed"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        result = await gh.create_issue("acme/app", "t", "b")
        assert isinstance(result, Err)
        assert result.error.kind == "github"
    finally:
        await client.aclose()


def test_salient_ci_error_pega_o_erro_no_meio_nao_o_teardown() -> None:
    # #652: o erro real (P3018) fica no MEIO do log; os post-steps (parar serviços) floodam o FIM.
    # salient_ci_error ancora no `##[error]` e devolve a janela do erro — não o lixo de teardown.
    erro = (
        "2026-12-17T16:18:43.30Z Applying migration `20261219120000_coupon_reissue`\n"
        "2026-12-17T16:18:43.57Z Error: P3018\n"
        "2026-12-17T16:18:43.57Z ERROR: functions in index predicate must be marked IMMUTABLE\n"
        "2026-12-17T16:18:43.64Z ##[error]Process completed with exit code 1."
    )
    teardown = "\n".join(
        f"2026-12-17T16:18:4{i}.00Z postgres LOG: shutting down; exited with exit code 1"
        for i in range(60)  # 60 linhas de teardown DEPOIS do erro (como no run real)
    )
    out = salient_ci_error(erro + "\n" + teardown)
    assert "functions in index predicate must be marked IMMUTABLE" in out  # pegou o erro
    assert "20261219120000_coupon_reissue" in out  # e o nome da migração (p/ a triagem)
    # o FLOOD de teardown (60 linhas) NÃO entrou — no máx a janelinha `depois` do ##[error]
    assert out.count("shutting down") <= 6
    assert "2026-12-17T16:18:43.57Z E" not in out  # timestamp ISO removido das linhas


def test_salient_ci_error_sem_marcador_cai_no_fim() -> None:
    # sem `##[error]` nem sinal fraco reconhecível → devolve o fim (melhor que nada).
    log = "\n".join(f"2026-12-17T16:18:4{i%10}.0Z linha {i}" for i in range(10))
    out = salient_ci_error(log, antes=3)
    assert "linha 9" in out and "linha 0" not in out


async def test_check_failures_sem_checks_read_puxa_o_log_do_job(
) -> None:
    # #455: sem `Checks:read` (403), a correção ficava CEGA — só via "✖ CI: failure", nunca o erro
    # real. Agora o fallback de Actions BAIXA o log do job que falhou e entrega o erro (ex.: P3018).
    sha = "aebf7219"
    log_do_job = (
        "2026-12-17T16:18:43.30Z Applying migration `20261219120000_coupon_reissue`\n"
        "2026-12-17T16:18:43.57Z Error: P3018\n"
        "2026-12-17T16:18:43.57Z ERROR: functions in index predicate must be marked IMMUTABLE\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p.endswith("/repos/acme/app/pulls/652"):
            return httpx.Response(200, json={"head": {"sha": sha}})
        if p.endswith(f"/commits/{sha}/check-runs"):
            return httpx.Response(403, json={"message": "Resource not accessible"})
        if p.endswith("/actions/runs"):
            return httpx.Response(200, json={"workflow_runs": [
                {"id": 99, "name": "CI", "conclusion": "failure",
                 "html_url": "https://github.com/acme/app/actions/runs/99"},
            ]})
        if p.endswith("/actions/runs/99/jobs"):
            return httpx.Response(200, json={"jobs": [
                {"id": 7, "name": "verify", "conclusion": "failure",
                 "steps": [{"name": "DB migrate", "conclusion": "failure"}]},
            ]})
        if p.endswith("/actions/jobs/7/logs"):
            return httpx.Response(200, text=log_do_job)
        return httpx.Response(404, json={"message": "unexpected " + p})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        gh = GithubAppClient(
            app_id="1", private_key="", installation_id="1", client=client, token="tok"
        )
        res = await gh.check_failures("acme/app", 652)
        assert isinstance(res, Ok)
        assert "✖ CI: failure" in res.value  # ainda traz o resumo do workflow
        assert "DB migrate" in res.value  # e o passo que falhou
        assert "functions in index predicate must be marked IMMUTABLE" in res.value  # o ERRO real
    finally:
        await client.aclose()
