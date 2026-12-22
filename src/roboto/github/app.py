"""Cliente GitHub App (D17/D21): autentica como app -> token de instalação -> REST.

Controle fino do fluxo: permissões fine-grained, N repos por org, tokens curtos. Aqui só o
necessário para **materializar o IssueDraft numa issue** (fonte da verdade, D15/D20). Não é
exercitado no CI com credencial real; o caminho REST é testado via httpx.MockTransport injetando
um token (o JWT/troca de token precisa de chave privada real).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx
import jwt

from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

# `##[error]` é o marcador AUTORITATIVO do Actions p/ o passo que falhou (um por falha real). Os
# sinais FRACOS só valem como fallback — os logs de SERVIÇO no teardown (postgres/redis) têm
# "ERROR:"/"exit code 1" benignos que, se tratados como âncora, roubam a janela do erro de verdade.
_CI_ERRO_FORTE = "##[error]"
_CI_ERRO_FRACO = (
    "error:", "✖", "✗", "err_pnpm", "exit status", "traceback", "assertionerror",
    "failed to", "fatal:", "npm err",
)


def salient_ci_error(
    texto: str, *, antes: int = 30, depois: int = 6, max_chars: int = 2500
) -> str:
    """Extrai o TRECHO do ERRO de um log de job de CI que falhou — NÃO o fim do log. O Actions
    despeja os post-steps (parar serviços, remover containers, limpeza) DEPOIS da falha, então pegar
    o fim traz só lixo de teardown e esconde o erro real (bug do #652: o P3018 da migração ficava no
    MEIO, cercado por ~180 linhas de teardown). Ancora no `##[error]` (o passo que falhou) e devolve
    a JANELA em volta — o contexto ANTES, onde mora a causa. Só cai nos sinais FRACOS se não houver
    `##[error]`. Tira o timestamp ISO de cada linha. Puro/testável."""
    linhas: list[str] = []
    for raw in texto.splitlines():
        s = raw.rstrip()
        if not s.strip():
            continue
        # linha do Actions: "2026-12-17T16:18:43.57Z <conteúdo>" → corta o timestamp ISO do começo
        if len(s) > 20 and s[:4].isdigit() and s[4] == "-" and s[10:11] == "T" and " " in s:
            s = s.split(" ", 1)[1]
        linhas.append(s)
    if not linhas:
        return ""
    ancoras = [i for i, ln in enumerate(linhas) if _CI_ERRO_FORTE in ln.lower()]
    if not ancoras:  # sem o marcador autoritativo → cai nos sinais fracos
        ancoras = [
            i for i, ln in enumerate(linhas) if any(sig in ln.lower() for sig in _CI_ERRO_FRACO)
        ]
    if not ancoras:
        return "\n".join(linhas[-antes:])[-max_chars:]  # nada reconhecível → fim (melhor que nada)
    manter: set[int] = set()
    for a in ancoras:
        manter.update(range(max(0, a - antes), min(len(linhas), a + depois + 1)))
    sel = [linhas[i] for i in sorted(manter)]
    return "\n".join(sel)[-max_chars:]


@dataclass(frozen=True)
class IssueRef:
    repo: str
    number: int
    url: str


# Campos NATIVOS de ligação de uma issue (GraphQL): hierarquia de sub-issues + task-lists tracked +
# cross-references do timeline. Usados em lote (aliases) por ``native_issue_links``.
_LINKS_FRAGMENT = (
    "number "
    "parent { number } "
    "subIssues(first: 50) { nodes { number } } "
    "trackedIssues(first: 50) { nodes { number } } "
    "trackedInIssues(first: 50) { nodes { number } } "
    "timelineItems(first: 100, itemTypes: [CROSS_REFERENCED_EVENT]) { nodes { "
    "__typename ... on CrossReferencedEvent { source { "
    "__typename ... on Issue { number } ... on PullRequest { number } } } } }"
)


def _node_numbers(connection: object) -> list[int]:
    """Números de uma connection GraphQL ``{nodes: [{number}]}`` (robusto a nulos)."""
    nodes = connection.get("nodes") if isinstance(connection, dict) else None
    out: list[int] = []
    for n in nodes or []:
        if isinstance(n, dict) and isinstance(n.get("number"), int):
            out.append(int(n["number"]))
    return out


def _collect_native_links(node: object, edges: list[tuple[int, int, str]]) -> None:
    """Acumula as arestas nativas de UMA issue (pai/origem → filha/destino) em ``edges``."""
    if not isinstance(node, dict) or not isinstance(node.get("number"), int):
        return
    this = int(node["number"])
    parent = node.get("parent")
    if isinstance(parent, dict) and isinstance(parent.get("number"), int):
        edges.append((int(parent["number"]), this, "subissue-native"))  # pai → esta
    for sub in _node_numbers(node.get("subIssues")):
        edges.append((this, sub, "subissue-native"))  # esta → filha
    for tracked in _node_numbers(node.get("trackedIssues")):
        edges.append((this, tracked, "subissue-native"))  # esta rastreia → filha
    for tracked_in in _node_numbers(node.get("trackedInIssues")):
        edges.append((tracked_in, this, "subissue-native"))  # rastreada em → esta é filha
    timeline = node.get("timelineItems")
    for item in (timeline.get("nodes") if isinstance(timeline, dict) else None) or []:
        source = item.get("source") if isinstance(item, dict) else None
        if isinstance(source, dict) and isinstance(source.get("number"), int):
            edges.append((int(source["number"]), this, "xref"))  # mencionada em N → esta


class GithubAppClient:
    def __init__(
        self,
        *,
        app_id: str,
        private_key: str,
        installation_id: str,
        api_base: str = "https://api.github.com",
        client: httpx.AsyncClient | None = None,
        token: str = "",
        timeout: float = 30.0,
    ) -> None:
        self._app_id = app_id
        self._private_key = private_key
        self._installation_id = installation_id
        self._api = api_base.rstrip("/")
        self._client = client
        self._token = token  # injetável (teste/cache); se vazio, gera via JWT
        self._timeout = timeout

    async def create_issue(self, repo: str, title: str, body: str) -> Result[IssueRef, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/issues",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"title": title, "body": body},
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(IssueRef(repo=repo, number=int(data["number"]), url=str(data["html_url"])))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"create_issue {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def open_pr(
        self, repo: str, *, title: str, body: str, head: str, base: str = "main",
        draft: bool = False,
    ) -> Result[IssueRef, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/pulls",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"title": title, "body": body, "head": head, "base": base, "draft": draft},
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(IssueRef(repo=repo, number=int(data["number"]), url=str(data["html_url"])))
        except httpx.HTTPStatusError as exc:
            # inclui o CORPO do GitHub: 422 diz o motivo real (ex.: "No commits between …", "A pull
            # request already exists"). Antes a msg era um chute de permissão que confundia.
            detalhe = (exc.response.text or "")[:300]
            return Err(Error("github", f"open_pr {repo}: {exc.response.status_code} {detalhe}"))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"open_pr {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_pr_label(self, repo: str, number: int, label: str) -> Result[None, Error]:
        """Adiciona um label a um PR/issue (APPEND — não clobbera os existentes). Usado p/ marcar
        `needs-human` quando o review escala (P0b): deixa o PR filtrável e sinaliza bloqueio."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/issues/{number}/labels",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"labels": [label]},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"add_pr_label {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def mark_pr_ready(self, repo: str, number: int) -> Result[None, Error]:
        """Promove um PR de DRAFT p/ ready-for-review (GraphQL `markPullRequestReadyForReview`).

        O fleet abre o PR SEMPRE como draft (não-mergeável) e só promove quando o review APROVA —
        assim um run escalado/não-aprovado nunca deixa um PR mergeável num clique (furo do
        run-1047/#399). Best-effort: se o GraphQL recusar, o PR fica draft (lado SEGURO)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            }
            got = await client.get(f"{self._api}/repos/{repo}/pulls/{number}", headers=headers)
            got.raise_for_status()
            node_id = str(got.json()["node_id"])
            mut = (
                "mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})"
                "{clientMutationId}}"
            )
            resp = await client.post(
                f"{self._api}/graphql", headers=headers,
                json={"query": mut, "variables": {"id": node_id}},
            )
            resp.raise_for_status()
            if errs := resp.json().get("errors"):
                return Err(Error("github", f"mark_pr_ready {repo}#{number}: {errs}"))
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"mark_pr_ready {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_pr(self, repo: str, number: int) -> Result[tuple[str, str], Error]:
        """(título, login do autor) do PR — p/ revisar PR de terceiros (reviewer≠autor)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            d = resp.json()
            return Ok((str(d.get("title", "")), str((d.get("user") or {}).get("login", ""))))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_pr {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_pr_diff(self, repo: str, number: int) -> Result[str, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github.v3.diff",
                },
            )
            resp.raise_for_status()
            return Ok(resp.text)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_pr_diff {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_pr_head(self, repo: str, number: int) -> Result[str, Error]:
        """Branch head do PR — p/ CORRIGIR um PR já aberto no seu próprio branch (B)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            return Ok(str(((resp.json() or {}).get("head") or {}).get("ref", "")))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_pr_head {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def comment_pr(self, repo: str, number: int, body: str) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/issues/{number}/comments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"body": body},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"comment_pr {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_pr_comments(self, repo: str, number: int) -> Result[list[str], Error]:
        """Corpos dos comentários do PR — contexto p/ o re-review não repetir (#151)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues/{number}/comments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"per_page": "30"},
            )
            resp.raise_for_status()
            return Ok([str(c.get("body", "")) for c in resp.json()])
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_pr_comments {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def submit_review(
        self, repo: str, number: int, body: str, comments: list[tuple[str, int, str]]
    ) -> Result[None, Error]:
        """Posta um PR review (event=COMMENT, não bloqueia — merge é humano) com comentários INLINE
        por (path, line) + um corpo-resumo. Trilha D (review estruturado). Linhas fora do diff que o
        GitHub recusar caem no 422 — tratamos como falha suave no chamador."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        inline = [
            {"path": path, "line": line, "side": "RIGHT", "body": cbody}
            for (path, line, cbody) in comments
        ]
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/pulls/{number}/reviews",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"event": "COMMENT", "body": body, "comments": inline},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"submit_review {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_recent_comments(
        self, repo: str
    ) -> Result[list[tuple[int, int, str]], Error]:
        """[(comment_id, issue_number, body)] dos comentários recentes (gatilho `@potter`, #166)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues/comments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"sort": "created", "direction": "desc", "per_page": "30"},
            )
            resp.raise_for_status()
            out: list[tuple[int, int, str]] = []
            for c in resp.json():
                tail = str(c.get("issue_url", "")).rsplit("/", 1)[-1]
                if tail.isdigit():
                    out.append((int(c["id"]), int(tail), str(c.get("body", ""))))
            return Ok(out)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"list_recent_comments {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def _ci_via_actions(
        self, client: httpx.AsyncClient, repo: str, sha: str, hdr: dict[str, str],
        *, with_logs: bool = False,
    ) -> tuple[bool, str]:
        """FALLBACK quando falta a permissão `Checks:read` (API de check-runs dá 403): lê o status
        da CI pela API de ACTIONS (precisa só de `Actions:read`, que o token do fleet costuma ter).
        Com `with_logs` (caminho da CORREÇÃO), BAIXA o log do(s) job(s) que falharam e extrai o ERRO
        REAL (ex.: a msg do Postgres/tsc) — senão a correção fica cega (adivinha e não fecha o PR,
        #455). Sem isso (caminho do POLL, a cada 60s) fica só no WORKFLOW (barato). Devolve
        `(algum_falhou, resumo)`."""
        resp = await client.get(
            f"{self._api}/repos/{repo}/actions/runs",
            headers=hdr, params={"head_sha": sha, "per_page": "50"},
        )
        resp.raise_for_status()
        runs = resp.json().get("workflow_runs", [])
        ruins = [r for r in runs if r.get("conclusion") in ("failure", "timed_out")]
        linhas: list[str] = []
        for r in ruins:
            cab = f"✖ {r.get('name', 'workflow')}: {r.get('conclusion')}"
            if r.get("html_url"):
                cab += f" ({r.get('html_url')})"
            linhas.append(cab)
            if with_logs:
                detalhe = await self._ci_failed_log(client, repo, int(r.get("id") or 0), hdr)
                if detalhe:
                    linhas.append(detalhe)
        return bool(ruins), "\n".join(linhas)[:4000]

    async def _ci_failed_log(
        self, client: httpx.AsyncClient, repo: str, run_id: int, hdr: dict[str, str]
    ) -> str:
        """Baixa o LOG do(s) job(s) que FALHARAM num workflow run e devolve o trecho do erro (via
        `tail_ci_log`). É o equivalente a `gh run view --log-failed`, só com `Actions:read`.
        Best-effort: sem run_id / erro de rede / sem log → '' (a correção segue com o resumo)."""
        if not run_id:
            return ""
        try:
            jr = await client.get(
                f"{self._api}/repos/{repo}/actions/runs/{run_id}/jobs",
                headers=hdr, params={"per_page": "50"},
            )
            jr.raise_for_status()
            jobs = [
                j for j in jr.json().get("jobs", [])
                if j.get("conclusion") in ("failure", "timed_out")
            ]
        except httpx.HTTPError:
            return ""
        partes: list[str] = []
        for j in jobs[:2]:  # no máx 2 jobs falhos (bound de custo — logs podem ser grandes)
            jid = int(j.get("id") or 0)
            if not jid:
                continue
            passo = next(
                (s.get("name") for s in (j.get("steps") or [])
                 if s.get("conclusion") in ("failure", "timed_out")),
                "",
            )
            try:
                lg = await client.get(
                    f"{self._api}/repos/{repo}/actions/jobs/{jid}/logs",
                    headers=hdr, follow_redirects=True,
                )
                if lg.status_code != 200:
                    continue
                trecho = salient_ci_error(lg.text)
            except httpx.HTTPError:
                continue
            if trecho:
                cab = f"  job {j.get('name', '')}" + (f" · passo '{passo}'" if passo else "")
                partes.append(cab + ":\n" + trecho)
        return "\n".join(partes)

    async def checks_failed(self, repo: str, sha: str) -> Result[bool, Error]:
        """True se algum check-run do commit falhou (gatilho check_suite failed, #166).
        Sem `Checks:read` (403), cai no fallback pela API de Actions (`_ci_via_actions`)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            hdr = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
            resp = await client.get(
                f"{self._api}/repos/{repo}/commits/{sha}/check-runs", headers=hdr
            )
            if resp.status_code == 403:  # sem Checks:read → status da CI via Actions (Actions:read)
                failed, _ = await self._ci_via_actions(client, repo, sha, hdr)
                return Ok(failed)
            resp.raise_for_status()
            runs = resp.json().get("check_runs", [])
            return Ok(any(r.get("conclusion") in ("failure", "timed_out") for r in runs))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"checks_failed {repo}@{sha}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def check_failures(self, repo: str, number: int) -> Result[str, Error]:
        """Resumo LEGÍVEL dos checks que FALHARAM no head do PR (nome + anotações file:line: msg),
        p/ ALIMENTAR a correção com o ERRO REAL da CI — não só a opinião do juiz, que lê o diff e
        pode não ver, ex.: um erro de tipo do tsc (#233). '' se nada falhou."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            hdr = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
            pr = await client.get(f"{self._api}/repos/{repo}/pulls/{number}", headers=hdr)
            pr.raise_for_status()
            sha = str(((pr.json() or {}).get("head") or {}).get("sha", ""))
            if not sha:
                return Ok("")
            cr = await client.get(
                f"{self._api}/repos/{repo}/commits/{sha}/check-runs", headers=hdr
            )
            if cr.status_code == 403:  # sem Checks:read → via Actions, COM o log do job que falhou
                _, resumo = await self._ci_via_actions(client, repo, sha, hdr, with_logs=True)
                return Ok(resumo)
            cr.raise_for_status()
            partes: list[str] = []
            for r in cr.json().get("check_runs", []):
                if r.get("conclusion") not in ("failure", "timed_out"):
                    continue
                out = r.get("output") or {}
                resumo = (out.get("summary") or out.get("title") or "").strip()
                linhas = [f"✖ {r.get('name', 'check')}" + (f": {resumo}" if resumo else "")]
                if out.get("annotations_count"):  # anotações = erros estruturados (os TSxxxx etc.)
                    url = f"{self._api}/repos/{repo}/check-runs/{r.get('id')}/annotations"
                    an = await client.get(url, headers=hdr)
                    if an.status_code == 200:
                        for a in (an.json() or [])[:20]:
                            msg = (a.get("message") or "").strip().splitlines()
                            linhas.append(
                                f"  {a.get('path', '')}:{a.get('start_line', '')} "
                                f"{msg[0] if msg else ''}"
                            )
                partes.append("\n".join(linhas))
            return Ok("\n".join(partes)[:2000])
        except httpx.HTTPError as exc:
            return Err(Error("github", f"check_failures {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def update_issue(
        self, repo: str, number: int, *, title: str, body: str
    ) -> Result[None, Error]:
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.patch(
                f"{self._api}/repos/{repo}/issues/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"title": title, "body": body},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"update_issue {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_assignee(self, repo: str, number: int, login: str) -> Result[None, Error]:
        """Atribui `login` como assignee da issue (o fleet "levanta a mão" ao assumir — #150).
        Idempotente no GitHub (não duplica). Best-effort: o chamador loga e segue em erro."""
        if not login:
            return Ok(None)
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/issues/{number}/assignees",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"assignees": [login]},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"add_assignee {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_issue_state(self, repo: str, number: int) -> Result[str, Error]:
        """Estado da issue ("open"|"closed") — usado pelo gate de dependência (J): não codar uma
        issue bloqueada por outra que ainda está aberta."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            return Ok(str(resp.json().get("state", "")))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_issue_state {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def set_issue_state(self, repo: str, number: int, state: str) -> Result[None, Error]:
        """Abre/fecha uma issue (`state` = "open" | "closed"). Usado pela recuperação (H): reverter
        um PR reabre a issue pra o fleet refazer."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.patch(
                f"{self._api}/repos/{repo}/issues/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"state": state},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"set_issue_state {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_open_issues(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str]], Error]:
        """Lista issues abertas (nº, título), excluindo PRs. Contrato usado pelo Telegram."""
        rich = await self.list_open_issues_rich(repo, limit=limit)
        if isinstance(rich, Err):
            return rich
        return Ok([(n, t) for n, t, _ in rich.value])

    async def list_open_issues_rich(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str, list[str]]], Error]:
        """Issues abertas com labels (nº, título, labels), excluindo PRs. Para o cockpit (Fatia 6).

        Só `state=open` — issues `closed` NUNCA entram; PRs também são excluídos.
        """
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"state": "open", "per_page": limit},
            )
            resp.raise_for_status()
            items: list[tuple[int, str, list[str]]] = []
            for x in resp.json():
                if not isinstance(x, dict) or "pull_request" in x:  # exclui PRs
                    continue
                labels = [
                    str(lbl.get("name", ""))
                    for lbl in x.get("labels", [])
                    if isinstance(lbl, dict)
                ]
                items.append((int(x["number"]), str(x.get("title", "")), labels))
            return Ok(items)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"list_open_issues {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_open_issues_full(
        self, repo: str, *, limit: int = 20
    ) -> Result[list[tuple[int, str, str, list[str], str, str]], Error]:
        """Issues abertas com CORPO (nº, título, corpo, labels, state, author), excluindo PRs. Para
        o mapa de issues: o corpo carrega as deps ("Parte do épico #N" / "Depende de #N"); o author
        permite pular issue de bot.

        Reusa o mesmo endpoint do ``list_open_issues_rich``, mas devolve também corpo/estado/autor —
        a listagem REST já traz todos, então não custa uma chamada por issue.
        """
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"state": "open", "per_page": limit},
            )
            resp.raise_for_status()
            items: list[tuple[int, str, str, list[str], str, str]] = []
            for x in resp.json():
                if not isinstance(x, dict) or "pull_request" in x:  # exclui PRs
                    continue
                labels = [
                    str(lbl.get("name", ""))
                    for lbl in x.get("labels", [])
                    if isinstance(lbl, dict)
                ]
                items.append(
                    (
                        int(x["number"]),
                        str(x.get("title", "")),
                        str(x.get("body") or ""),
                        labels,
                        str(x.get("state", "open")),
                        str((x.get("user") or {}).get("login", "")),
                    )
                )
            return Ok(items)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"list_open_issues_full {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def native_issue_links(
        self, repo: str, numbers: list[int]
    ) -> Result[list[tuple[int, int, str]], Error]:
        """Arestas NATIVAS do GitHub via GraphQL: sub-issues (parent/subIssues), trackedIssues/
        trackedInIssues e cross-references do timeline ("mentioned in #N"). Devolve (source, target,
        kind) com kind ∈ {"subissue-native","xref"}, no sentido pai/origem → filha/destino.

        Enriquecimento: as NOSSAS deps são a fonte primária. **Degrada gracioso** — se o GraphQL
        recusar os campos (API nativa indisponível/preview), devolve o que já coletou (ou vazio) em
        vez de falhar o mapa. Consulta em lotes (aliases) p/ não bater 1 request por issue.
        """
        if not numbers:
            return Ok([])
        parts = repo.split("/")
        if len(parts) != 2:
            return Ok([])
        owner, name = parts
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        edges: list[tuple[int, int, str]] = []
        try:
            token = await self._installation_token(client)
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            }
            for start in range(0, len(numbers), 50):
                batch = numbers[start : start + 50]
                aliases = "\n".join(
                    f"n{num}: issue(number: {num}) {{ {_LINKS_FRAGMENT} }}" for num in batch
                )
                query = (
                    "query($owner:String!,$name:String!){"
                    "repository(owner:$owner,name:$name){" + aliases + "}}"
                )
                resp = await client.post(
                    f"{self._api}/graphql",
                    headers=headers,
                    json={"query": query, "variables": {"owner": owner, "name": name}},
                )
                resp.raise_for_status()
                data = resp.json()
                if data.get("errors"):  # campo nativo recusado → degrada com o que já temos
                    return Ok(edges)
                repo_obj = (data.get("data") or {}).get("repository") or {}
                for num in batch:
                    _collect_native_links(repo_obj.get(f"n{num}"), edges)
            return Ok(edges)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"native_issue_links {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_issue(self, repo: str, number: int) -> Result[tuple[str, str, str], Error]:
        """Retorna (title, body, author_login) da issue — p/ o gate de prontidão antes de impl (D28)
        e p/ pular issue de bot (author). O REST já traz `user.login`, sem custo extra."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            author = str((data.get("user") or {}).get("login", ""))
            return Ok((str(data.get("title", "")), str(data.get("body") or ""), author))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_issue {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def get_issue_labels(self, repo: str, number: int) -> Result[list[str], Error]:
        """Nomes dos labels da issue — p/ o gate de prontidão barrar `status:blocked` (D28/J)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/issues/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok([str(lab.get("name", "")) for lab in (data.get("labels") or [])])
        except httpx.HTTPError as exc:
            return Err(Error("github", f"get_issue_labels {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def find_open_pr(self, repo: str, head_branch: str) -> Result[int | None, Error]:
        """Nº do PR aberto do branch, ou None. Idempotência contra PRs vivos (não duplica)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            head = f"{repo.split('/')[0]}:{head_branch}"
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"head": head, "state": "open"},
            )
            resp.raise_for_status()
            data = resp.json()
            return Ok(int(data[0]["number"]) if data else None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"find_open_pr {repo} {head_branch}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_open_prs(self, repo: str) -> Result[list[tuple[int, str, str]], Error]:
        """(número, head_sha, autor) dos PRs abertos — alimenta o POLLING (B, #166). O autor deixa o
        polling pular PRs de bot (renovate/dependabot)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"state": "open", "per_page": "50"},
            )
            resp.raise_for_status()
            out = [
                (
                    int(p["number"]),
                    str((p.get("head") or {}).get("sha", "")),
                    str((p.get("user") or {}).get("login", "")),
                )
                for p in resp.json()
            ]
            return Ok(out)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"list_open_prs {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def list_open_prs_titled(
        self, repo: str
    ) -> Result[list[tuple[int, str, str]], Error]:
        """(número, título, autor) dos PRs abertos — alimenta a lista de 'Revisar PR' no cockpit
        (escolher em vez de digitar o número). Mesmo endpoint, só muda o que extrai do payload."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"state": "open", "per_page": "50"},
            )
            resp.raise_for_status()
            out = [
                (
                    int(p["number"]),
                    str(p.get("title") or ""),
                    str((p.get("user") or {}).get("login", "")),
                )
                for p in resp.json()
            ]
            return Ok(out)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"list_open_prs_titled {repo}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def set_issue_state_label(
        self, repo: str, number: int, label: str
    ) -> Result[None, Error]:
        """Troca as labels `status:*` da issue pela `label` (preserva as demais) — projeção do
        estado canônico do daemon (Trilha A, #161). GitHub cria a label se ela não existir."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        hdr = {"Accept": "application/vnd.github+json"}
        try:
            token = await self._installation_token(client)
            hdr["Authorization"] = f"Bearer {token}"
            got = await client.get(
                f"{self._api}/repos/{repo}/issues/{number}/labels", headers=hdr
            )
            got.raise_for_status()
            current = [str(x["name"]) for x in got.json()]
            # PRESERVA o bloqueio (humano/refino): o projetor gerencia os status derivados de run,
            # mas NÃO tira `status:blocked`/`blocked` (quem tira é o humano ou o graph-doctor quando
            # as deps fecham). Senão um run em WAITING sobrescreveria o bloqueio legítimo e a issue
            # seria implementada mesmo bloqueada.
            _preserve = ("status:blocked", "blocked")
            keep = [n for n in current if not n.startswith("status:") or n in _preserve]
            if current == keep + [label]:
                return Ok(None)  # já está certo — não bate na API à toa
            resp = await client.put(
                f"{self._api}/repos/{repo}/issues/{number}/labels",
                headers=hdr,
                json={"labels": keep + [label]},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"set_issue_state_label {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def add_label(self, repo: str, number: int, label: str) -> Result[None, Error]:
        """ADICIONA uma label à issue (POST — não mexe nas demais, ao contrário do
        ``set_issue_state_label`` que troca os `status:*`). Usado p/ MARCAR a issue canônica de
        needs-human (ex.: 'needs-human:device'), ponto de convergência do dedup. GitHub cria a label
        se não existir; re-adicionar é idempotente (não duplica)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.post(
                f"{self._api}/repos/{repo}/issues/{number}/labels",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"labels": [label]},
            )
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"add_label {repo}#{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def remove_label(self, repo: str, number: int, label: str) -> Result[None, Error]:
        """Remove UMA label da issue (DELETE). O médico do grafo usa p/ tirar o `status:blocked`
        velho. Label ausente (404) = sucesso (idempotente — não havia o que remover)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        hdr = {"Accept": "application/vnd.github+json"}
        try:
            token = await self._installation_token(client)
            hdr["Authorization"] = f"Bearer {token}"
            from urllib.parse import quote

            resp = await client.delete(
                f"{self._api}/repos/{repo}/issues/{number}/labels/{quote(label, safe='')}",
                headers=hdr,
            )
            if resp.status_code == 404:
                return Ok(None)  # a label já não estava lá
            resp.raise_for_status()
            return Ok(None)
        except httpx.HTTPError as exc:
            return Err(Error("github", f"remove_label {repo}#{number} {label}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def pr_merged(self, repo: str, number: int) -> Result[bool, Error]:
        """True se o PR foi MERGEADO (detecta o merge humano sem webhook — fecha o run local)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            return Ok(bool(resp.json().get("merged")))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"pr_merged {repo} #{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def pr_mergeable_state(self, repo: str, number: int) -> Result[str, Error]:
        """`mergeable_state` do PR: ``clean`` (pronto — sem conflito E checks obrigatórios verdes),
        ``unstable`` (check não-obrigatório pendente/falho), ``dirty`` (conflito), ``blocked``,
        ``behind``, ``unknown`` (o GitHub ainda computa). O auto-merge resiliente (#370) só mergeia
        em ``clean`` — assim NÃO corre com a CI (ao contrário do 405 do review one-shot)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.get(
                f"{self._api}/repos/{repo}/pulls/{number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            return Ok(str(resp.json().get("mergeable_state") or "unknown"))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"pr_mergeable_state {repo} #{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def update_pr_branch(self, repo: str, number: int) -> Result[str, Error]:
        """Atualiza a branch do PR com a BASE (PUT .../update-branch — merge de `base` na `head`).
        Resolve o PR que ficou `behind`/`dirty` porque outro PR mergeou na base (fila de PRs, #374).
        O GitHub resolve "só-behind" e conflito TRIVIAL sozinho. Retorna ``updated`` (sucesso),
        ``conflict`` (422 — conflito de conteúdo real, precisa resolver à mão/motor) ou ``Err``."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.put(
                f"{self._api}/repos/{repo}/pulls/{number}/update-branch",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            if resp.status_code == 422:  # merge conflict entre base e head → não dá p/ só rebasear
                return Ok("conflict")
            resp.raise_for_status()
            return Ok("updated")
        except httpx.HTTPError as exc:
            return Err(Error("github", f"update_pr_branch {repo} #{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def merge_pr(self, repo: str, number: int) -> Result[bool, Error]:
        """Mergeia o PR (PUT .../merge, SQUASH p/ histórico limpo). Usado SÓ pelo auto-merge
        (toggle ROBOTO_AUTO_MERGE), quando a review aprovou + CI verde. Co-autor já tirado no push.
        True = mergeado; Err se o GitHub recusar (ex.: conflito, branch protegida)."""
        owns = self._client is None
        client = (
            self._client if self._client is not None else httpx.AsyncClient(timeout=self._timeout)
        )
        try:
            token = await self._installation_token(client)
            resp = await client.put(
                f"{self._api}/repos/{repo}/pulls/{number}/merge",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"merge_method": "squash"},
            )
            resp.raise_for_status()
            return Ok(bool(resp.json().get("merged")))
        except httpx.HTTPError as exc:
            return Err(Error("github", f"merge_pr {repo} #{number}: {exc}"))
        finally:
            if owns:
                await client.aclose()

    async def _installation_token(self, client: httpx.AsyncClient) -> str:
        if self._token:
            return self._token
        now = int(time.time())
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": self._app_id},
            self._private_key,
            algorithm="RS256",
        )
        resp = await client.post(
            f"{self._api}/app/installations/{self._installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"},
        )
        resp.raise_for_status()
        self._token = str(resp.json()["token"])
        return self._token
