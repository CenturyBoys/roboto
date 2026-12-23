"""Laços periódicos que dão "pernas" ao sistema (D3): poll do canal, outbox worker, sweeper.

`run_periodic` é o laço genérico (para limpo via `asyncio.Event`); os ticks são funções puras já
testadas (`publish_outbox`, `sweep`) ou `poll_tick` (drena o canal e despacha). Um tick que falha
não derruba o laço.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from roboto.agents.breakdown import is_epic
from roboto.agents.refiner import IssueDraft
from roboto.agents.review import check_issue_readiness
from roboto.app.code_intel_brief import code_intel_brief
from roboto.app.deps import preserve_links
from roboto.app.engine_loop import TurnOutcome, drive_turn
from roboto.app.env_metrics import DiskMetrics
from roboto.app.epic_closing import extract_children
from roboto.app.epic_driver import drive_epic
from roboto.app.epic_signal import assess_epic, epic_advisory
from roboto.app.inbound import dispatch_inbound
from roboto.app.memory import recall_block
from roboto.app.related_issues import related_issues_block
from roboto.app.repo_profile import read_agents_conventions
from roboto.app.web_research import research_block, research_is_critical
from roboto.channels.model import OutboundMessage
from roboto.channels.port import Channel
from roboto.engines.port import CodingEngine
from roboto.issues.port import Issue, IssueId, IssueProvider
from roboto.llm.decide import Decider
from roboto.llm.port import ModelGateway, Transcriber
from roboto.orchestrator.model import Error, GithubEvent, Run, RunState
from roboto.orchestrator.store import Store
from roboto.persona import anchor_line
from roboto.result import Err, Ok, Result

if TYPE_CHECKING:
    from roboto.app.postmortem import FalhaPorAssinatura

# Marcadores que delimitam o CORPO LIMPO da issue na saída do refino: o motor pode narrar/pensar
# fora deles, mas o "📝 Aplicar na issue" extrai só o que está ENTRE eles (sem preâmbulo).
ISSUE_BODY_START = "===ISSUE-INICIO==="
ISSUE_BODY_END = "===ISSUE-FIM==="

# limite de tentativas do self-check de DoR no refino (1 proposta + 1 correção) — teto a tokens
_REFINE_MAX_ATTEMPTS = 2


def _marked_body(msgs: list[str]) -> str:
    """Corpo entre os marcadores da última mensagem que os tiver (vazio se não houver).

    Mesma âncora do `console._extract_proposal` (miolo `ISSUE-INICIO`/`ISSUE-FIM`, imune à quebra
    dos `===`). Usado pelo self-check de DoR: valida o que o humano veria no "📝 Aplicar".
    """
    start = ISSUE_BODY_START.strip("=")
    end = ISSUE_BODY_END.strip("=")
    for text in reversed(msgs):
        if start in text:
            inner = text.split(start, 1)[1].split(end, 1)[0]
            cleaned = inner.strip().strip("=").strip()
            if cleaned:
                return cleaned
    return ""


def _engine_auth_error(text: str) -> bool:
    """A mensagem é um erro de AUTENTICAÇÃO do motor (assinatura OAuth)? Frases exatas do CLI — não
    bare '401'/'oauth' (apareceriam em conteúdo legítimo). Um refino sem corpo + este erro = FALHA,
    não 'proposta emitida'. #455"""
    low = text.lower()
    return any(
        s in low
        for s in (
            "failed to authenticate",
            "oauth access token",
            "token has expired",
            "oauth token revoked",
            "re-authenticate to continue",
        )
    )


def _refine_prompt(
    repo: str, issue_id: str, contexto: str, correction: str = "", persona: str = ""
) -> str:
    base = (
        f"{anchor_line(persona)}"
        f"Refine a issue #{issue_id} do repo {repo}.{contexto}\n\n"
        "Seu trabalho é ESCREVER a issue refinada — NÃO executar a tarefa dela. Mesmo que a issue "
        "fale em 'discovery'/'mapear'/'levantar', você NÃO faz o levantamento agora: você descreve "
        "COMO fazê-lo (escopo + critérios). "
        "LIMITE DURO: no máximo ~10 consultas de leitura só pra fundamentar; prefira code-intel "
        "(workspace_symbols/find_references) a Read de arquivo inteiro. NÃO varra o repo. "
        "Atingindo ~10 consultas (ou antes), PARE e EMITA a proposta — terminar com a issue é "
        "OBRIGATÓRIO, mesmo que você não tenha explorado tudo. "
        "NÃO edite arquivos nem abra PR. A proposta DEVE ter as QUATRO seções, nesta ordem e com "
        "estes títulos exatos: `## Contexto`, `## Escopo`, `## Critérios de aceite` (itens "
        "'- [ ]') e `## DoD` (itens '- [ ]'). NUNCA omita o DoD; se faltar info, preencha com o "
        "razoável — mas as quatro seções SEMPRE aparecem.\n\n"
        f"IMPORTANTE: emita o CORPO FINAL da issue — e NADA MAIS — entre as linhas "
        f"`{ISSUE_BODY_START}` e `{ISSUE_BODY_END}`, cada marcador sozinho em sua própria linha. "
        "Dentro dos marcadores vá direto ao markdown da issue (sem 'vou propor', sem comentários, "
        "sem cercas de código). Qualquer explicação sua deve ficar FORA dos marcadores.\n\n"
        "Se o contexto trouxer uma seção `## Fontes (pesquisa web ...)`, BASEIE a decisão nessas "
        "fontes e CITE as URLs no corpo — a pesquisa já foi feita; não tente buscar de novo."
    )
    return base + correction


async def run_periodic(
    tick: Callable[[], Awaitable[object]], interval: float, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        try:
            await tick()
        except Exception:  # resiliência: um tick com erro não mata o laço
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


async def process_run_tick(
    engine: CodingEngine,
    store: Store,
    *,
    tenant: str,
    chat_id: str,
    now: Callable[[], datetime],
    lease_seconds: int = 300,
) -> None:
    """Pega o próximo run da fila e dispara o motor de coding (D22). Fila vazia = no-op."""
    moment = now()
    run = await store.claim_next_queued(tenant, moment, lease_seconds)
    if run is None:
        return
    await drive_turn(engine, store, run=run, chat_id=chat_id, now=moment)


async def process_refine_tick(
    engine: CodingEngine,
    store: Store,
    github: IssueProvider,
    *,
    tenant: str,
    chat_id: str,
    now: Callable[[], datetime],
    lease_seconds: int = 1800,
    tavily_key: str = "",
    gateway: ModelGateway | None = None,
    decider: Decider | None = None,
    code_intel: bool = False,
    persona: str = "",
    auto_apply_dor: bool = False,
) -> None:
    """Refino ENGINE-SCOPED (trilha O, Fatia 6/C): o motor LÊ o repo e propõe a issue fundamentada.

    Pega um run `agent='refine'`, injeta o corpo atual da issue como contexto e roda o motor com um
    prompt read-only (lê o repo, NÃO edita). Os eventos viram feed ao vivo (session_event). Fecha a
    reclamação do refino cego: aqui o agente realmente lê o código (env.ts, usos de X, etc.).
    """
    moment = now()
    run = await store.claim_next_queued(tenant, moment, lease_seconds, agent="refine")
    if run is None:
        return
    title = f"#{run.issue_id}"
    contexto = ""
    corpo_original = ""  # preservar vínculos (épico/deps) que o refino possa soltar ao reescrever

    # adapter p/ a porta de contexto (related_issues): (repo, nº) → Result[(título, corpo)] —
    # traduz o Issue canônico do novo get_issue p/ a tupla que related_issues_block espera.
    async def _fetch_issue(repo: str, number: int) -> Result[tuple[str, str], Error]:
        got_i = await github.get_issue(IssueId.github(repo, number))
        if isinstance(got_i, Err):
            return got_i
        return Ok((got_i.value.title, got_i.value.body))

    if run.issue_id.isdigit():
        got = await github.get_issue(IssueId.github(run.repo, int(run.issue_id)))
        if isinstance(got, Ok):
            title, corpo = got.value.title, got.value.body
            corpo_original = corpo
            contexto = f"\n\nIssue atual — título: {title}\nCorpo atual:\n{corpo}"
            # pesquisa web HARNESS-DRIVEN (determinismo): gate em 2 degraus (keyword + Jev) decide a
            # CRITICIDADE; se crítica, o harness roda o Tavily e INJETA as fontes (modelo lê e cita,
            # não invoca tool — #203/#222).
            if tavily_key and await research_is_critical(title, corpo, decider=decider):
                block = await research_block(
                    title, corpo, tavily_key=tavily_key, gateway=gateway
                )
                if block:
                    contexto += "\n\n" + block
            # issues relacionadas (#N no corpo: "Depende de #244", "épico #67"): o harness LÊ e
            # injeta o contexto delas — consultar ≠ mexer, o refino segue read-only. Determinístico
            # (modelo local não busca sozinho — mesma lição do web/code-intel).
            self_id = int(run.issue_id) if run.issue_id.isdigit() else None
            related = await related_issues_block(
                run.repo, corpo, _fetch_issue, self_id=self_id
            )
            if related:
                contexto += "\n\n" + related

    # convenções do repo-alvo (E) + recall da memória (G): mesmas injeções do impl. O refino decide
    # ESCOPO melhor conhecendo as convenções do repo e as decisões/fatos passados — harness injeta
    # (determinístico), em vez de depender do modelo "ler o AGENTS.md" ou "lembrar". Best-effort.
    conventions = read_agents_conventions(f"/work/{run.repo}")
    if conventions:
        contexto += "\n\n" + conventions
    memory = await recall_block(store, tenant, f"{title} {contexto}"[:2000])
    if memory:
        contexto += "\n\nMEMÓRIA RELEVANTE (second brain — decisões/fatos anteriores):\n" + memory

    # code-intel brief (F): injeta catálogo de tools semânticas + repo_map no prompt do refino —
    # mesmo motivo do impl (modelo subusa navegação; o harness reduz o navegar às cegas). Antes só
    # o impl recebia; o refiner navegava quase cego (medido: 0 code-intel). Best-effort (server
    # mudo → ""). Fora da thread do evento (síncrono) via to_thread.
    if code_intel:
        brief = await asyncio.to_thread(code_intel_brief, f"/work/{run.repo}")
        if brief:
            contexto += "\n\n" + brief

    # (b) DoR shift-left no refino: o motor VALIDA o próprio rascunho antes de propor e, se
    # reprovar, recebe o motivo (missing) e corrige — sem round-trip humano (determinismo primeiro).
    # O corte é o MESMO gate estrutural do `implement` (`check_issue_readiness`): a proposta não
    # chega ao humano falhando no DoR por um motivo que o código já sabe apontar.
    correction = ""
    verdict = None
    for _ in range(_REFINE_MAX_ATTEMPTS):
        prompt = _refine_prompt(run.repo, run.issue_id, contexto, correction, persona)
        res = await drive_turn(engine, store, run=run, chat_id=chat_id, now=now(), prompt=prompt)
        if isinstance(res, Err):
            return  # motor falhou: drive_turn já marcou FAILED
        if res.value is TurnOutcome.WAITING:
            return  # pausou esperando humano: deixa como está (não finaliza)
        events = await store.session_events(run.id, 0, 500)
        msgs = [e.text for e in events if e.kind == "message" and e.text.strip()]
        body = _marked_body(msgs)
        if not body:
            break  # sem marcadores: não dá p/ validar DoR — segue p/ terminal
        verdict = check_issue_readiness(IssueDraft(title=title, body=body))
        if verdict.ready:
            break
        correction = (
            "\n\nATENÇÃO: a proposta anterior REPROVOU no gate de prontidão (DoR). Faltou: "
            f"{'; '.join(verdict.missing)}. Corrija reescrevendo o CORPO COMPLETO entre os "
            "marcadores. Os itens verificáveis '- [ ]' precisam estar SOB '## Critérios de aceite' "
            "(vale dentro de subtítulos '### ...').\n\nCorpo anterior:\n" + body
        )

    # refino FALHOU, não "concluído": o motor não produziu corpo E deixou um erro de autenticação
    # (ex.: 401 OAuth expirado/revogado). Antes isso ia a DONE + "Proposta emitida" (status falso).
    # Agora marca FAILED com o motivo — terminal igual (solta o lock), mas honesto. #455
    if not body:
        err = next((m for m in msgs if _engine_auth_error(m)), None)
        if err:
            await store.append_session_event(
                run.tenant, run.id, "message", now(),
                text=f"⚠️ refino falhou: o motor não autenticou — {err.strip()[:180]}",
            )
            await store.set_state(run.id, RunState.FAILED, now())
            return

    # GATE DE VERIFICABILIDADE shift-left (Verifier's Law): classifica os Critérios de aceite.
    # Critério IRREDUTÍVEL (device físico real, QA manual, decisão de produto) → abre issue
    # needs-human JÁ AGORA (antes de gastar impl+correção) e a issue segue só no verificável. Mata o
    # desperdício do #431 (60k tokens p/ descobrir "precisa de device") na raiz.
    if body and run.issue_id.isdigit():
        from roboto.app.verify_gate import evaluate, extract_criteria, needs_human_body

        _gv = evaluate(extract_criteria(body))
        if _gv.needs_human:
            await github.create_issue(
                run.repo,
                f"[needs-human] #{run.issue_id}: verificação humana",
                needs_human_body(int(run.issue_id), _gv.humano),
            )
            await store.append_session_event(
                run.tenant, run.id, "message", now(),
                text=f"🧑‍💼 refino: {len(_gv.humano)} critério(s) IRREDUTÍVEL(is) → "
                "abri issue needs-human; a issue segue só com o verificável.",
            )

    # refino é TERMINAL após propor (não há PR a verificar): vai a DONE para NÃO segurar o lock
    # (tenant, issue) em 'verifying'/'running' — senão trava a implementação na mesma issue (#165).
    await store.set_state(run.id, RunState.DONE, now())
    # AUTO-APPLY do DoR (régua de autonomia): aplicar o corpo refinado na issue é ação de BAIXO
    # risco (edição reversível de registro). No free/normal (`auto_apply_dor`) um DoR que PASSOU no
    # gate aplica sozinho — sem round-trip humano. No careful, vira proposta (OK manual).
    # Alto risco (merge/delete) NUNCA entra aqui. Se o update falhar, cai no caminho manual.
    aplicado = False
    if auto_apply_dor and verdict is not None and verdict.ready and body and run.issue_id.isdigit():
        # GUARD determinístico: o refino não pode SOLTAR o vínculo com o épico/deps ao reescrever o
        # corpo (senão a filha desliga do pai — bug #567/#568 × #77). Reinjeta o que sumiu.
        body = preserve_links(corpo_original, body)
        upd = await github.update_issue(
            IssueId.github(run.repo, int(run.issue_id)), title=title, body=body
        )
        aplicado = isinstance(upd, Ok)
    if aplicado:
        nota = "✅ DoR aplicado automaticamente na issue (autonomia free/normal)."
    elif verdict is not None and verdict.ready:
        nota = "✅ DoR: proposta pronta para aplicar."
    elif verdict is not None:
        nota = f"⚠️ DoR ainda incompleto após correção: {'; '.join(verdict.missing)}"
    else:
        nota = "Proposta emitida (sem marcadores para validar o DoR)."
    # right-sizing (#239): issue BEM ESTRUTURADA mas tamanho-ÉPICO passa no DoR e depois trava o
    # coder/review (raiz = escopo, não modelo). Avisa pra quebrar em sub-issues (determinístico).
    if body:
        # right-sizing SEMÂNTICO (não contagem): o sinal é "entrega mais de 1 artefato que seria um
        # PR separado?" — Tier 0 determinístico + Jev no ambíguo (`assess_epic`). SÓ surfa, nunca
        # bloqueia; só com confiança alta (mata o falso+ da contagem, ex.: #297, 9 critérios).
        advisory = epic_advisory(await assess_epic(title, body, decider))
        if advisory:
            nota += f"\n\n{advisory}"
    await store.append_session_event(run.tenant, run.id, "message", now(), text=nota)
    if verdict is not None and verdict.ready and body:
        # second brain (Fatia 1): grava a DECISÃO de escopo do refino — greppável; o refino/impl de
        # issues RELACIONADAS injeta via recall. Bounded + dedup por ref (1 vigente por issue).
        resumo = " ".join(body.split())[:400]
        await store.remember(
            run.tenant, f"Refino #{run.issue_id} ({title}): {resumo}",
            kind="decisão", ref=f"#{run.issue_id}", now=now(), unique_by_ref=True,
        )


class _EpicSource(Protocol):
    # porta de issue (Trilha P): o driver lê as abertas (c/ corpo) + os comentários do épico (índice
    # do breakdown) por id. Converte p/ tupla internamente p/ o drive_epic (puro, inalterado).
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]: ...

    async def get_issue(self, id: IssueId) -> Result[Issue, Error]: ...

    async def get_comments(self, id: IssueId) -> Result[list[str], Error]: ...


async def process_driver_tick(
    store: Store,
    github: _EpicSource,
    *,
    tenant: str,
    repos: list[str],
    now: Callable[[], datetime],
    budget_usd: float = 0.0,
    wip_limit: int = 0,
    autonomy: str = "free",
    trigger_label: str = "",
) -> None:
    """Auto-advance do épico (régua de autonomia): o harness chama o próximo passo sozinho. No
    free/normal, re-roda o driver dos ÉPICOS abertos pra mover cada filha pela escada do passo —
    esqueleto→`refine`, pronta→`impl` (roteado por DoR) — respeitando o TETO de budget do épico e o
    WIP. NÃO auto-subdivide (criar sub-issue é ação maior → fica no ▶ manual) e NÃO mergeia (o merge
    é sempre humano). No `careful` o driver só anda no botão ▶. É o que fecha o laço: você liga o
    nível e o fleet avança refine→impl→PR sozinho, parando no gate humano do merge."""
    if autonomy not in ("free", "normal"):
        return
    moment = now()
    runs = await store.list_runs(tenant, 300)
    active = {RunState.QUEUED, RunState.RUNNING, RunState.VERIFYING}
    # BACKOFF (anti-burn): não re-despacha pra sempre uma issue que FALHA. Passou de N falhas de
    # impl, o driver PARA de re-tentar — precisa de humano. Era a causa do "15 runs da mesma issue
    # queimando sem fechar". ROBOTO_DRIVER_MAX_FAILS (0 = sem limite). O ▶ manual ignora o backoff.
    _max_fails = int(os.environ.get("ROBOTO_DRIVER_MAX_FAILS", "3") or "3")

    async def _subdivide(_n: int) -> list[int]:
        return []  # auto-subdividir cria issue nova → ação maior; fica no ▶ manual

    def _as_rows(issues: list[Issue]) -> list[tuple[int, str, str, list[str], str]]:
        # converte a Issue canônica p/ a tupla que o drive_epic (puro) consome — sem tocar nele.
        return [(i.id.number, i.title, i.body, i.labels, i.state) for i in issues]

    for repo in repos:
        listed = await github.list_open_issues_full(repo, limit=100)
        if not isinstance(listed, Ok):
            continue
        epics = [i.id.number for i in listed.value if is_epic(i.title, i.body)]
        if not epics:
            continue

        async def _list_full(r: str) -> list[tuple[int, str, str, list[str], str]]:
            res = await github.list_open_issues_full(r, limit=100)
            return _as_rows(res.value) if isinstance(res, Ok) else []

        async def _is_active(n: int, _repo: str = repo) -> bool:
            # "não despachar": impl/refine RODANDO, OU já houve um impl que CONCLUIU (DONE). impl
            # DONE = issue já implementada (PR aberto/mergeado) ou no-op deliberado ("já feito/
            # revalidado") — re-despachar gera o LOOP (#86→#90→#95 na mesma issue). Refine DONE NÃO
            # bloqueia (refinada → segue pro impl). (#455)
            for x in runs:
                if x.repo != _repo or x.issue_id != str(n):
                    continue
                if x.agent in ("impl", "refine") and x.state in active:
                    return True
                if x.agent == "impl" and x.state is RunState.DONE:
                    return True
            return False

        async def _dispatch(n: int, _repo: str = repo) -> bool:
            # BACKOFF: issue que já falhou demais → não re-despacha (para o burn; chama humano).
            if _max_fails > 0:
                fails = sum(
                    1 for x in runs
                    if x.agent == "impl" and x.repo == _repo and x.issue_id == str(n)
                    and x.state is RunState.FAILED
                )
                if fails >= _max_fails:
                    logging.getLogger(__name__).warning(
                        "driver: #%s falhou %dx — backoff, não re-despacho (precisa de humano)",
                        n, fails,
                    )
                    return False
            # mesma régua do botão: esqueleto (DoR incompleto) → refine; pronta → impl.
            agent = "impl"
            got = await github.get_issue(IssueId.github(_repo, n))
            # GATE OPT-IN POR LABEL (#484): com trigger_label setado, o driver só toca filhas que
            # CARREGAM a label (ex.: `dogfood`). Vazio = reage a tudo (compat c/ arenavalendo). Sem
            # isto, uma 2ª instância varria TODAS as issues do repo-alvo (bug do dogfood #484).
            if trigger_label and isinstance(got, Ok):
                labels = {str(x).lower() for x in got.value.labels}
                if trigger_label.lower() not in labels:
                    return False
            if isinstance(got, Ok):
                if not check_issue_readiness(
                    IssueDraft(title=got.value.title, body=got.value.body)
                ).ready:
                    agent = "refine"
            ev = GithubEvent(
                tenant=tenant, repo=_repo, issue_id=str(n), agent=agent,
                idempotency_key=f"{agent}:{_repo}:{n}:{moment.isoformat()}",
            )
            await store.insert_run_if_absent(ev, moment)
            return True

        async def _spend_for(nums: list[int]) -> float:
            alvo = {str(n) for n in nums}
            total = 0.0
            for x in runs:
                if x.issue_id in alvo:
                    _tok, cost = await store.cost_for_execution(x.id)
                    total += cost
            return total

        for epic in epics:
            # filhas do ÍNDICE do breakdown (as linhas "- [ ] #N — …" postadas no épico): adota as
            # que perderam/nunca tiveram o marcador "Parte do épico #N" no corpo (senão ficam órfãs
            # do driver — nunca implementadas — mas contadas pelo epic-closing, travando o épico).
            idx: frozenset[int] = frozenset()
            got_comments = await github.get_comments(IssueId.github(repo, epic))
            if isinstance(got_comments, Ok):
                idx = frozenset(n for n, _t in extract_children(got_comments.value))
            await drive_epic(
                repo=repo, epic=epic, list_full=_list_full, is_active=_is_active,
                dispatch=_dispatch, wip_limit=wip_limit, budget_usd=budget_usd,
                spend_for=_spend_for, subdivide=_subdivide, index_children=idx,
            )


async def process_stall_watchdog(
    store: Store, *, tenant: str, now: datetime, zombie_timeout_s: float,
    is_live: Callable[[int], bool], verbose: bool = False, workdir_root: str = "/work",
    max_retries: int = 1,
    delivered: Callable[[Run], Awaitable[bool]] | None = None,
) -> list[int]:
    """Watchdog de RUN ZUMBI (fora do motor). O idle-timeout do motor vive DENTRO do processo; se
    ele morre calado (crash, OOM, saída sem FINISHED — ex.: motor abriu o PR mas não sinalizou),
    ninguém marca o run → fica RUNNING pra sempre. Aqui, do lado do daemon: run RUNNING mudo há >
    zombie_timeout (e SEM sessão viva no hub) = processo morto.

    SELF-HEAL (crash costuma ser transitório): re-enfileira o run 1x (`attempt++`) antes de desistir
    — recupera sozinho sem humano. Morreu DE NOVO (attempt >= max_retries) → dead_letter (FAILED +
    motivo observável), aí é humano. Sempre libera a branch na hora (o worktree vazaria senão).
    Devolve os ids RECLAMADOS (re-enfileirados + dead-letter)."""
    log = logging.getLogger(__name__)
    from roboto.app.workspace import remove_run_worktree

    mortos: list[int] = []
    for r in await store.list_runs(tenant, 200):
        if r.state is not RunState.RUNNING or is_live(r.id):
            continue
        last = await store.last_session_event_at(r.id) or r.updated_at
        silencio = (now - last).total_seconds()
        if silencio > zombie_timeout_s:
            # ENTREGUE? (#485): run mudo que JÁ empurrou sua branch / abriu PR NÃO é zumbi — o motor
            # concluiu e só não sinalizou FINISHED. Re-tentar aqui APAGARIA o worktree e FALHARIA o
            # run embora o PR exista (foi o run 5 do dogfood: PR #485 aberto, run marcado failed).
            # Detecta a entrega e marca DONE — o fluxo normal de PR/review assume daqui.
            if delivered is not None and await delivered(r):
                await store.append_session_event(
                    r.tenant, r.id, "message", now,
                    text="✅ watchdog: run mudo mas a branch/PR JÁ foi entregue — marco DONE (sem "
                    "re-tentar; o PR segue no fluxo de review).",
                )
                await store.set_state(r.id, RunState.DONE, now)
                log.info("watchdog: run %s (issue %s) mudo porém ENTREGUE → DONE", r.id, r.issue_id)
                continue
            motivo = (
                f"watchdog: run RUNNING sem evento há {int(silencio)}s "
                f"(> {int(zombie_timeout_s)}s) — processo do motor morto/sumido"
            )
            await store.append_session_event(r.tenant, r.id, "message", now, text="⚠️ " + motivo)
            # libera a branch NA HORA: o run morreu fora do `finally` do tick (que removeria o
            # worktree), senão o worktree isolado vaza e o `correct` colide no checkout (run 316).
            await remove_run_worktree(r.repo, r.id, workdir_root=workdir_root)
            if r.attempt < max_retries:
                # SELF-HEAL: re-enfileira (attempt++) — crash transitório se auto-cura sem humano.
                await store.set_state(r.id, RunState.QUEUED, now, attempt=r.attempt + 1)
                await store.append_session_event(
                    r.tenant, r.id, "message", now,
                    text=f"🔄 watchdog: re-enfileirando (tentativa {r.attempt + 1}) — "
                    "crash transitório do motor?",
                )
                log.warning(
                    "watchdog: run %s (issue %s) zumbi → RETRY %d [%ds mudo]",
                    r.id, r.issue_id, r.attempt + 1, int(silencio),
                )
            else:
                # já re-tentou e morreu de novo → dead-letter (não loopa); humano decide.
                await store.dead_letter_run(r.id, f"{motivo} (após {r.attempt} retry)", now)
                log.warning(
                    "watchdog: run %s (issue %s) zumbi DE NOVO → dead-letter [%ds mudo]",
                    r.id, r.issue_id, int(silencio),
                )
            mortos.append(r.id)
        elif verbose:
            log.debug(
                "watchdog: run %s RUNNING ok, %ds de silêncio (limite %ds)",
                r.id, int(silencio), int(zombie_timeout_s),
            )
    return mortos


async def process_worktree_reaper(
    store: Store, *, tenant: str, repos: list[str], workdir_root: str = "/work",
) -> dict[str, list[int]]:
    """Reaper de WORKTREE ÓRFÃO (#368): recolhe o worktree isolado de todo run NÃO-ativo. Ativo =
    run não-terminal no DB (queued/running/verifying/waiting); worktree de run terminal/ausente vaza
    quando o processo morre sem passar pelo `finally` do tick (rebuild, kill) e, como `/work` é
    persistente, sobrevive ao restart — acumula e prende a branch `roboto/run-<id>` (o `correct`
    colide ao dar checkout). Roda no boot + periódico. Devolve {repo: [ids recolhidos]}."""
    from roboto.app.workspace import reconcile_worktrees

    runs = await store.list_runs(tenant, 500)
    active = {
        r.id for r in runs
        if r.state not in (RunState.DONE, RunState.FAILED, RunState.ABANDONED)
    }
    log = logging.getLogger(__name__)
    out: dict[str, list[int]] = {}
    for repo in repos:
        reaped = await reconcile_worktrees(repo, active, workdir_root=workdir_root)
        if reaped:
            out[repo] = reaped
            log.info("worktree-reaper: %s recolheu %d órfão(s): %s", repo, len(reaped), reaped)
    return out


async def process_clone_reaper(
    store: Store, *, tenant: str, repos: list[str], workdir_root: str = "/work",
) -> list[str]:
    """Reaper de CLONE PRINCIPAL órfão (#471): remove clones de repos que saíram de config.repos.
    Nunca remove enquanto houver run ativo no repo (guard determinístico). Roda no boot + periódico.
    Devolve a lista de repos removidos."""
    from roboto.app.workspace import reconcile_clones

    runs = await store.list_runs(tenant, 500)
    # repos com run não-terminal: o clone não pode ser removido enquanto um run estiver em voo
    active_run_repos = {
        r.repo for r in runs
        if r.state not in (RunState.DONE, RunState.FAILED, RunState.ABANDONED)
    }
    log = logging.getLogger(__name__)
    removed = await reconcile_clones(
        set(repos), active_run_repos, workdir_root=workdir_root
    )
    for repo in removed:
        log.info("clone-reaper: %s removeu clone de %s", tenant, repo)
    return removed


async def process_hygiene_tick(
    store: Store,
    *,
    tenant: str,
    now: Callable[[], datetime],
    disk_reader: Callable[[], DiskMetrics | None] | None = None,
    docker: Callable[[list[str]], tuple[int, str]] | None = None,
    gc_pct: float = 85.0,
    cache_cap_gb: float = 20.0,
    worktree_max_age_days: int = 7,
    workdir_root: str = "/work",
) -> dict[str, object] | None:
    """Agente de higiene PERIÓDICO (#472): monitora o disco e, SÓ quando aperta, roda o GC do docker
    + o reaper de worktrees velhos. DETERMINÍSTICO (limiar, nunca LLM) e AUDITADO.

    Barato no caso comum: uma leitura de disco. Disco < ``gc_pct`` (ou ilegível) → no-op. Disco ≥
    ``gc_pct`` → orquestra as OPERAÇÕES JÁ EXISTENTES (``hygiene.gc_docker`` + ``reap_worktrees``) —
    não reimplementa limpeza — e PERSISTE o 'última limpeza' (``HYGIENE_LAST_RUN`` no app_config:
    ``{at, freed_gb, summary}``) p/ o cockpit mostrar. REUSA o leitor de disco do ``env_metrics`` e
    o ``_docker`` do ``service_provision`` (injetáveis → testável sem disco/docker real).

    Degrada com elegância: docker/disco ausente vira log + no-op, NUNCA derruba o daemon (o
    ``run_periodic`` também já isola o tick, mas aqui não contamos com isso — tratamos na fonte).
    Devolve o registro gravado (ou ``None`` quando no-op), p/ observabilidade/teste."""
    from roboto.app.env_metrics import read_disk
    from roboto.app.hygiene import gc_docker, reap_worktrees
    from roboto.app.service_provision import _docker as default_docker

    log = logging.getLogger(__name__)
    reader = disk_reader or (lambda: read_disk("/"))
    try:
        disco = reader()
    except OSError as exc:  # leitor custom pode lançar; o default já degrada p/ None
        log.warning("higiene: leitura de disco falhou (%s) — pulo o tick", type(exc).__name__)
        return None
    if disco is None:
        return None  # disco ilegível → no-op (não sabemos; não limpamos à toa)
    pct = disco.percent
    if pct < gc_pct:
        return None  # folgado: caso comum, só a leitura de disco (barato)

    dk = docker or default_docker
    # runs ATIVOS (não-terminais): o reaper por-idade NUNCA recolhe worktree de run vivo.
    active_ids = {
        r.id for r in await store.list_runs(tenant, 500)
        if r.state not in (RunState.DONE, RunState.FAILED, RunState.ABANDONED)
    }
    # OPERAÇÕES já existentes/testadas (#469/#471) — este tick só orquestra + audita.
    gc = gc_docker(dk, cache_cap_gb=cache_cap_gb)
    reap = reap_worktrees(
        workdir_root, max_age_days=worktree_max_age_days,
        now=lambda: now().timestamp(), active_run_ids=active_ids,
    )
    freed = round(gc.freed_gb, 2)
    partes: list[str] = [f"disco a {pct:g}% ≥ {gc_pct:g}%"]
    if gc.total_removed():
        partes.append(f"docker: {gc.total_removed()} item(ns), ~{freed:g} GB")
    reaped = reap.total_removed()
    if reaped:
        partes.append(f"worktrees velhos: {reaped}")
    erros = gc.errors + reap.errors
    if erros:
        partes.append(f"{len(erros)} degradação(ões)")
    summary = " · ".join(partes)
    record = {"at": now().isoformat(), "freed_gb": freed, "summary": summary}
    # PERSISTE o 'última limpeza' (1 blob JSON no app_config — o mesmo mecanismo da config viva).
    await store.set_app_config({"HYGIENE_LAST_RUN": json.dumps(record)}, now())
    log.info("higiene: %s", summary)
    return record


async def poll_tick(
    channel: Channel,
    store: Store,
    *,
    repo: str,
    gateway: ModelGateway,
    transcriber: Transcriber,
    now: Callable[[], datetime],
    github: IssueProvider | None = None,
    tenant: str | None = None,
    engine_scope: bool = False,
    forge: str = "github", forge_host: str = "",  # URL de display por forge (Q6); default = github
) -> None:
    # retoma o cursor persistido (D30): no restart não relê mensagens já processadas
    if tenant is not None:
        saved = await store.get_channel_offset(tenant, "telegram")
        if saved is not None:
            channel.cursor = str(saved)
    polled = await channel.poll()
    if isinstance(polled, Err):
        return
    for msg in polled.value:
        result = await dispatch_inbound(
            msg, repo=repo, gateway=gateway, transcriber=transcriber,
            store=store, now=now(), github=github, engine_scope=engine_scope,
            forge=forge, forge_host=forge_host,
        )
        if isinstance(result, Ok) and result.value.reply:
            await channel.send(OutboundMessage(chat_id=msg.chat_id, text=result.value.reply))
    if tenant is not None and channel.cursor is not None:
        await store.set_channel_offset(tenant, "telegram", int(channel.cursor), now())


class _EpicReviewGithub(Protocol):
    # porta de issue (Trilha P): superset do EpicClosingGithub (p/ passar a act_on_verdict) +
    # get_issue (ler o corpo do épico). Tudo por IssueId.
    async def get_issue(self, id: IssueId) -> Result[Issue, Error]: ...
    async def list_open_issues_full(
        self, workspace: str, *, limit: int = 50
    ) -> Result[list[Issue], Error]: ...
    async def get_comments(self, id: IssueId) -> Result[list[str], Error]: ...
    async def comment(self, id: IssueId, body: str) -> Result[None, Error]: ...
    async def set_issue_state(self, id: IssueId, state: str) -> Result[None, Error]: ...
    async def create_issue(self, workspace: str, title: str, body: str) -> Result[Any, Error]: ...


def _epic_review_prompt(
    repo: str, epic: int, title: str, body: str, children: list[tuple[int, str]]
) -> str:
    """Prompt do review de fechamento ENGINE-SCOPED: manda o motor LER O CÓDIGO (não adivinhar pelos
    títulos — era a causa do loop #77) e confirmar cada item do DoD antes de apontar lacuna."""
    entregues = "\n".join(f"- #{n} — {t}" for n, t in children) or "- (ver índice no épico)"
    return (
        f"Você é REVISOR de ÉPICOS. Avalie se o ÉPICO #{epic} foi cumprido PONTA A PONTA — mas NÃO "
        f"adivinhe pelos títulos: LEIA O CÓDIGO do repositório `{repo}` para CONFIRMAR cada item. "
        "Use as ferramentas de leitura (grep/read/find) para verificar no código REAL se os "
        "entregáveis do DoD existem (funções, arquivos, testes). Só aponte lacuna CONFIRMADA "
        "ausente lendo o código — NÃO invente lacuna por falta de certeza (prefira 'nenhuma').\n\n"
        f"ÉPICO: {title}\n\nOBJETIVO / DoD (corpo do épico):\n{body}\n\n"
        f"SUB-ISSUES ENTREGUES (todas fechadas):\n{entregues}\n\n"
        "Ao TERMINAR a leitura, responda EXATAMENTE neste formato (em português):\n"
        "VEREDITO: completo|incompleto\n"
        "RESUMO: <2-4 linhas citando ARQUIVOS/FUNÇÕES que você LEU como evidência>\n"
        "LACUNAS:\n- <cada lacuna CONFIRMADA ausente no código; se não houver, escreva 'nenhuma'>"
    )


def _verdict_text(msgs: list[str]) -> str:
    """A última mensagem do motor que contém o VEREDITO (ele fala antes de concluir)."""
    for m in reversed(msgs):
        if "VEREDITO" in m.upper():
            return m
    return msgs[-1] if msgs else ""


async def process_epic_review_tick(
    engine: CodingEngine, store: Store, github: _EpicReviewGithub, *,
    tenant: str, chat_id: str, now: Callable[[], datetime],
    lease_seconds: int = 1800, autoclose: bool = False, max_followups: int = 2,
    base: str = "main", repo_bases: Mapping[str, str] | None = None,
) -> None:
    """Review de fechamento de épico ENGINE-SCOPED: o motor LÊ O CÓDIGO do repo e dá o veredito —
    fim do juiz cego que avaliava só pelos títulos e inventava lacunas, loopando o #77. Claima um
    run `agent='epic-review'` (enfileirado pelo trigger `process_epic_closing_tick`), roda o motor
    com um prompt de verificação read-only, parseia VEREDITO/LACUNAS e age via `act_on_verdict`
    (parecer / follow-up com circuit-breaker / fecha / escala)."""
    from roboto.app.epic_closing import act_on_verdict, extract_children, parse_conclusion
    from roboto.app.git_ops import GitError, SubprocessGit, resolve_base

    moment = now()
    run = await store.claim_next_queued(tenant, moment, lease_seconds, agent="epic-review")
    if run is None:
        return
    if not run.issue_id.isdigit():
        await store.set_state(run.id, RunState.FAILED, now())
        return
    epic = int(run.issue_id)
    epic_id = IssueId.github(run.repo, epic)
    got = await github.get_issue(epic_id)
    if not isinstance(got, Ok):
        await store.set_state(run.id, RunState.FAILED, now())
        return
    title, body = got.value.title, got.value.body
    gc = await github.get_comments(epic_id)
    comments = gc.value if isinstance(gc, Ok) else []
    children = extract_children(comments)
    # RESETA o workdir p/ a BASE (ex.: develop) ANTES do motor LER — o /work é compartilhado e pode
    # estar numa branch stale de outro run; sem isto o motor leria o código ERRADO e daria veredito
    # falso (mataria o propósito de "ler o código"). reset_to_base = fetch + reset --hard + clean.
    eff_base = await resolve_base(
        run.repo, repo_bases, base, lambda: SubprocessGit(f"/work/{run.repo}").default_branch()
    )
    try:
        await SubprocessGit(f"/work/{run.repo}").reset_to_base(eff_base)
    except GitError:
        await store.append_session_event(
            run.tenant, run.id, "message", now(),
            text=f"⚠️ review de épico: não preparei o workdir na base `{eff_base}` — não rodo "
            "lendo código errado.",
        )
        await store.set_state(run.id, RunState.FAILED, now())
        return
    prompt = _epic_review_prompt(run.repo, epic, title, body, children)
    res = await drive_turn(engine, store, run=run, chat_id=chat_id, now=now(), prompt=prompt)
    if isinstance(res, Err):
        return  # drive_turn já marcou FAILED (com motivo no feed)
    if res.value is TurnOutcome.WAITING:
        return  # pausou esperando humano
    events = await store.session_events(run.id, 0, 500)
    msgs = [e.text for e in events if e.kind == "message" and e.text.strip()]
    conc = parse_conclusion(_verdict_text(msgs))
    acao = await act_on_verdict(
        github, run.repo, epic, conc, children, comments,
        autoclose=autoclose, max_followups=max_followups,
    )
    await store.append_session_event(
        run.tenant, run.id, "message", now(),
        text=f"🧮 review de fechamento do épico #{epic}: {acao} "
        f"(veredito: {'completo' if conc.completo else 'incompleto'}, lido do código).",
    )
    await store.set_state(run.id, RunState.DONE, now())


async def process_postmortem_tick(
    store: Store,
    github: IssueProvider,
    *,
    tenant: str,
    repo: str,
    now: datetime,
    janela_dias: int = 7,
    limiar_minimo: int = 3,
    gerente_callback: Callable[[FalhaPorAssinatura], Awaitable[None]] | None = None,
) -> list[int]:
    """Tick do laço de POST-MORTEM (#477): agrega as dead-letters por ASSINATURA e, p/ cada
    assinatura RECORRENTE (>= ``limiar_minimo``) na janela de ``janela_dias``, abre UMA issue de
    harness (idempotente) no ``repo`` do fleet + grava um ``MemoryFact``. Determinístico (sem LLM) —
    fecha o laço falha→análise→tarefa. Devolve os nºs de issue criados."""
    from roboto.app.postmortem import (
        agregar_falhas,
        candidatos_acima,
        emitir_tarefas_postmortem,
    )

    janela = timedelta(days=janela_dias)
    grupos = await agregar_falhas(store, tenant, janela, agora=now, limiar_minimo=limiar_minimo)
    candidatos = candidatos_acima(grupos, limiar_minimo)
    if not candidatos:
        return []
    criadas = await emitir_tarefas_postmortem(
        candidatos, github, store, tenant=tenant, repo=repo, janela=janela, now=now,
        gerente_callback=gerente_callback,
    )
    if criadas:
        logging.getLogger(__name__).info(
            "post-mortem: abri %d issue(s) de harness p/ assinaturas recorrentes: %s",
            len(criadas), criadas,
        )
    return criadas


async def process_doc_audit_tick(
    store: Store,  # noqa: ARG001 — mantém a assinatura dos ticks (store p/ futuro MemoryFact)
    github: IssueProvider,
    *,
    tenant: str,
    repo: str,
    workdir: str,
    now: datetime,
    limiar: int = 3,
) -> list[int]:
    """Tick de AUDITORIA DE DOC (Tier 2 da skill ``demote-docs``): varre os docs canônicos do repo
    em ``workdir`` por prosa TRANSITÓRIA (regex CALIBRADAS, sem LLM) e, se houver docs com >=
    ``limiar``
    smells, abre UMA issue de demote (idempotente pelo título) com os achados ``file:line``. A
    reescrita/rebaixamento (Nível 3) é do humano — o harness só diagnostica e rascunha a tarefa.
    Determinístico. Devolve ``[nº da issue]`` ou ``[]``."""
    from roboto.app.doc_audit import format_demote_body, load_config, now_date, scan_repo

    cfg = load_config(workdir)
    por_doc = scan_repo(workdir, cfg, now=now_date(now))
    candidatos = {doc: sm for doc, sm in por_doc.items() if len(sm) >= limiar}
    if not candidatos:
        return []
    titulo = "[doc-audit] docs com prosa transitória (candidatos a demote)"
    abertas = await github.list_open_issues_full(repo, limit=200)
    if isinstance(abertas, Ok) and any(i.title == titulo for i in abertas.value):
        return []  # idempotente: já há uma issue aberta p/ a auditoria
    res = await github.create_issue(repo, titulo, format_demote_body(candidatos, limiar=limiar))
    if not isinstance(res, Ok):
        return []
    numero = res.value.id.number
    logging.getLogger(__name__).info(
        "doc-audit: %d doc(s) com prosa transitória acima do limiar → issue #%d",
        len(candidatos), numero,
    )
    return [numero]
