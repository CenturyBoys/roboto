"""Endpoints de breakdown de épico no cockpit (#203, inc. 4): propor (sem criar) + aplicar (OK)."""

from __future__ import annotations

import httpx

from roboto.issues.port import Issue, IssueId, IssueRef
from roboto.llm.port import ChatMessage, Completion, Tier
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import InMemoryStore
from roboto.result import Ok, Result
from roboto.web.console import build_console

_TOKEN = "console-secret"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}
# corpo com sinais de épico: palavra "épico" + ≥8 checkboxes = is_epic True
_EPIC_BODY = "Este épico cobre várias frentes.\n" + "\n".join(f"- [ ] item {i}" for i in range(9))


class _Issues:
    def __init__(self, body: str) -> None:
        self._body = body
        self.created: list[tuple[str, str]] = []
        self.comments: list[tuple[int, str]] = []
        self._next = 300

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
        return Ok(Issue(id=id, title=f"issue #{id.number}", body=self._body))

    async def create_issue(
        self, workspace: str, title: str, body: str
    ) -> Result[IssueRef, Error]:
        n = self._next
        self._next += 1
        self.created.append((title, body))
        return Ok(IssueRef(id=IssueId.github(workspace, n), url=f"https://x/{n}"))

    async def comment(self, id: IssueId, body: str) -> Result[None, Error]:
        self.comments.append((id.number, body))
        return Ok(None)


class _Gw:
    def __init__(self, text: str) -> None:
        self._t = text

    async def complete(
        self, messages: list[ChatMessage], tier: Tier
    ) -> Result[Completion, Error]:
        return Ok(Completion(text=self._t, model="fake"))


def _console(store: InMemoryStore, **kw: object) -> httpx.AsyncClient:
    app = build_console(store, tenant="acme", token=_TOKEN, **kw)  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console")


async def test_implement_recusa_epico_por_label() -> None:
    # #455: implementar uma issue com label `epic` é barrado (épico se DESTRINCHA, não se implementa
    # direto). Era o buraco do run #75 no #632 (motor abriu, viu "é épico", não editou → FAILED).
    store = InMemoryStore()
    ready = "## Contexto\nx\n## Escopo\ny\n## Critérios de aceite\n- [ ] z\n## DoD\n- [ ] ci"

    class _EpicIssues(_Issues):
        async def get_issue_labels(self, id: IssueId) -> Result[list[str], Error]:
            return Ok(["epic", "status:in-progress"])

    issues = _EpicIssues(ready)
    async with _console(store, issues=issues, default_repo="acme/app") as c:
        r = await c.post("/issues/632/implement", headers=_AUTH)
    assert r.status_code == 409
    assert r.json().get("epic") is True
    # nada foi enfileirado (o épico não virou run de impl)
    assert [x for x in await store.list_runs("acme", 10) if x.agent == "impl"] == []


async def test_propose_returns_items_without_creating() -> None:
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    reply = "ITEM: ADR\n- escrever\nITEM: logger\n- mascarar PII\n"
    async with _console(store, issues=issues, default_repo="acme/app", gateway=_Gw(reply)) as c:
        body = (
            await c.post("/issues/66/breakdown", headers=_AUTH, json={"transcript": []})
        ).json()
    assert body["question"] is None
    assert [i["title"] for i in body["items"]] == ["ADR", "logger"]
    assert body["items"][1]["depends_on_prev"] is True
    assert issues.created == []  # PROPOR não cria nada (OK humano vem no /apply)


class _GwBoom:
    """Gateway que EXPLODE se chamado — prova que o atom-gate barra ANTES de gastar o motor."""

    async def complete(
        self, messages: list[ChatMessage], tier: Tier
    ) -> Result[Completion, Error]:
        raise AssertionError("gateway não deveria ser chamado: issue é átomo")


async def test_propose_atomo_nao_destrincha_e_nao_chama_motor() -> None:
    # e2e do #486: spike de discovery de artefato único → atom=true, NADA proposto/criado, e o
    # motor (gateway) nem é chamado. O título "Pesquisar ..." dispara is_single_deliverable.
    class _SpikeIssues(_Issues):
        async def get_issue(self, id: IssueId) -> Result[Issue, Error]:
            return Ok(Issue(id=id, title="Pesquisar e validar precedente de contrato",
                            body=_EPIC_BODY))

    store = InMemoryStore()
    issues = _SpikeIssues(_EPIC_BODY)
    async with _console(store, issues=issues, default_repo="acme/app", gateway=_GwBoom()) as c:
        body = (await c.post("/issues/66/breakdown", headers=_AUTH, json={})).json()
    assert body["atom"] is True
    assert body["items"] is None and body["question"] is None
    assert body["verdict"]["status"] == "block"
    assert issues.created == []


async def test_apply_bloqueia_quando_so_cerimonia() -> None:
    # gate pré-apply (#359): se o humano mandar só passos de cerimônia, recusa com 422 e não cria.
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    payload = {"items": [
        {"title": "Consolidar o registro", "points": ["x"]},
        {"title": "Fechar a issue", "points": ["y"]},
    ]}
    async with _console(store, issues=issues, default_repo="acme/app") as c:
        r = await c.post("/issues/66/breakdown/apply", headers=_AUTH, json=payload)
    assert r.status_code == 422
    assert r.json()["verdict"]["status"] == "block"
    assert issues.created == []


async def test_propose_rejects_non_epic() -> None:
    store = InMemoryStore()
    issues = _Issues("uma coisa só, sem sinais de épico")
    async with _console(
        store, issues=issues, default_repo="acme/app", gateway=_Gw("ITEM: x\n- y")
    ) as c:
        r = await c.post("/issues/66/breakdown", headers=_AUTH, json={})
    assert r.status_code == 409


async def test_propose_returns_question() -> None:
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    async with _console(
        store, issues=issues, default_repo="acme/app", gateway=_Gw("PERGUNTA: quantos apps?")
    ) as c:
        body = (await c.post("/issues/66/breakdown", headers=_AUTH, json={})).json()
    assert body["items"] is None and "quantos apps" in body["question"]


async def test_apply_creates_chained_subissues() -> None:
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    payload = {
        "items": [
            {"title": "ADR", "points": ["escrever"], "depends_on_prev": False},
            {"title": "logger", "points": ["mascarar PII"], "depends_on_prev": True},
        ]
    }
    async with _console(store, issues=issues, default_repo="acme/app") as c:
        body = (
            await c.post("/issues/66/breakdown/apply", headers=_AUTH, json=payload)
        ).json()
    assert [x["number"] for x in body["created"]] == [300, 301]
    assert "Depende de #300" in issues.created[1][1]  # 2ª encadeia na 1ª
    assert "épico #66" in issues.created[0][1]  # referencia o épico
    assert issues.comments and issues.comments[0][0] == 66  # índice comentado no épico


async def test_apply_requires_items() -> None:
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    async with _console(store, issues=issues, default_repo="acme/app") as c:
        r = await c.post("/issues/66/breakdown/apply", headers=_AUTH, json={"items": []})
    assert r.status_code == 400


async def test_breakdown_requires_auth() -> None:
    store = InMemoryStore()
    issues = _Issues(_EPIC_BODY)
    async with _console(store, issues=issues, default_repo="acme/app", gateway=_Gw("x")) as c:
        assert (await c.post("/issues/66/breakdown", json={})).status_code == 401
        assert (await c.post("/issues/66/breakdown/apply", json={})).status_code == 401


async def test_dispatch_recusa_repo_fora_de_config() -> None:
    # #483: despachar em repo FORA de config.repos (rastreados) era inseguro — o run virava órfão,
    # era deletado e derrubava o processo (FK no session_event). O guard recusa com 409.
    store = InMemoryStore()
    issues = _Issues("## Contexto\nx\n## Critérios de aceite\n- [ ] z")
    async with _console(store, issues=issues, default_repo="acme/app", repos=["acme/app"]) as c:
        # repo rastreado passa o guard (segue pro fluxo normal, não 409-de-repo)
        ok = await c.post("/issues/5/implement?repo=acme/app", headers=_AUTH)
        assert "não está em config.repos" not in ok.text
        # repo NÃO rastreado → 409 do guard
        bad = await c.post("/issues/5/implement?repo=CenturyBoys/roboto", headers=_AUTH)
    assert bad.status_code == 409 and "não está em config.repos" in bad.text
    # nada enfileirado pro repo não-rastreado
    assert [x for x in await store.list_runs("acme", 10) if x.repo == "CenturyBoys/roboto"] == []
