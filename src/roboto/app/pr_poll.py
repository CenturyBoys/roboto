"""Gatilho por POLLING de atividade de PR (Trilha B, #166) — AGNÓSTICO: um adapter de plataforma
lista os PRs abertos; o NÚCLEO decide o quê revisar, com DEBOUNCE (não re-revisa a cada commit).

Sem webhook (decisão do dono): um laço periódico pergunta "o que mudou?". Para cada PR aberto:
- `head_sha` mudou vs o visto antes → marca ATIVIDADE (reinicia o debounce); guarda o sha visto.
- `head_sha` == último já revisado → nada (já avaliado neste estado).
- estável há ≥ `debounce` e ainda não revisado → ESTABILIZOU → dispara a avaliação desse sha.

A avaliação reusa o run `agent='correct'` (process_correct_tick): ele RE-REVISA o PR e, se reprovar,
corrige; se aprovar, comenta "nada a ajustar". Estado por PR vive no banco (`pr_review_state`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from roboto.app.infra_signals import NAO_TENTATIVA_SINAIS
from roboto.issues.port import PrId, PullRequestProvider
from roboto.orchestrator.model import GithubEvent, PrState
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok

_log = logging.getLogger(__name__)
# avisa UMA vez por (tenant,repo) que o token não lê os check-runs (sem Checks:read) — senão o 403
# vira "CI verde" silencioso (achado no #318) e o poll fica cego p/ CI, sem ninguém saber.
_checks_blind_warned: set[tuple[str, str]] = set()
# PRs onde o cap de `correct` já estourou (avisa 1x por PR, não a cada tick).
_correct_cap_warned: set[tuple[str, str, int]] = set()


@dataclass(frozen=True)
class PrDecision:
    number: int
    sha: str
    dispatch: bool  # True = estabilizou e deve ser avaliado agora
    new_state: PrState
    ci_recheck: bool = False  # dispatch por CI que VIROU vermelha num sha JÁ avaliado (re-check)


def decide_pr(
    number: int,
    head_sha: str,
    prev: PrState | None,
    now: datetime,
    debounce: timedelta,
    *,
    ci_failed: bool = False,
) -> PrDecision:
    """Decisão PURA do poller para um PR (determinismo primeiro; testável sem rede/banco).
    `ci_failed=True` (check_suite falhou, #166) ANTECIPA o disparo — não espera o debounce."""
    if prev is None:
        # 1ª vez que vejo este PR: registra atividade, NÃO avalia ainda (espera estabilizar)
        return PrDecision(number, head_sha, False, PrState(head_sha, now, ""))
    if head_sha != prev.last_seen_sha:
        # mudou desde a última checagem → reinicia o debounce (preserva o que já foi revisado).
        # PRESERVA approved/merge_tries (replace): o poll NÃO é dono do gate de merge — quem seta é
        # o review (True) e o auto-merge/conflito (False). Antes reconstruía o PrState do zero e
        # zerava approved → ~60s após o review o auto-merge perdia o gate e o run ficava preso em
        # verifying pra sempre (causa-raiz dos limbos). O review grava last_seen_sha="" (sem o sha
        # real), então o poll via "mudou" e apagava — por isso preservamos aqui.
        return PrDecision(
            number, head_sha, False,
            replace(prev, last_seen_sha=head_sha, last_activity_at=now),
        )
    if head_sha == prev.reviewed_sha:
        # já avaliamos ESTE commit. MAS a CI é ortogonal ao commit: um check lento (ex.: `scan` de
        # segurança) pode VIRAR vermelho DEPOIS do review. Resiliência: re-dispara o `correct` (que
        # tria a CI) mesmo sem commit novo — UMA vez (dedup pela chave de idempotência do run, com
        # namespace próprio p/ não colidir com o correct do review). Sem isto, CI que flipa
        # pós-review fica invisível pro poll (o buraco que o #318 expôs).
        if ci_failed:
            return PrDecision(number, head_sha, True, prev, ci_recheck=True)
        return PrDecision(number, head_sha, False, prev)  # avaliado e CI ok → nada a fazer
    if ci_failed or now - prev.last_activity_at >= debounce:
        # CI falhou OU estável há ≥ debounce, e ainda não avaliado → dispara e marca como avaliado.
        # PRESERVA approved/merge_tries (replace) — o poll não zera o gate de merge (ver acima).
        stable = replace(prev, last_seen_sha=head_sha, reviewed_sha=head_sha)
        return PrDecision(number, head_sha, True, stable)
    return PrDecision(number, head_sha, False, prev)  # estável, mas ainda dentro do debounce


def is_bot_author(login: str) -> bool:
    """`True` se o autor do PR é um bot (renovate/dependabot/github-actions etc.). O polling PULA
    esses — o fleet não deve revisar/corrigir PR de bot de dependência (gasta token à toa)."""
    low = login.lower()
    return low.endswith("[bot]") or "renovate" in low or "dependabot" in low


async def process_pr_poll_tick(
    github: PullRequestProvider,
    store: Store,
    *,
    tenant: str,
    repos: list[str],
    now: Callable[[], datetime],
    debounce_seconds: int = 1800,
    max_correct: int = 3,
    resolve_conflicts: bool = False,
    trigger_label: str = "",
) -> None:
    """Laço do gatilho por polling (#166): por repo, lista os PRs abertos, aplica o debounce e, para
    cada PR que ESTABILIZOU num sha novo, enfileira um run `agent='correct'` (re-review → corrige/
    avisa). Idempotente pelo sha (não re-dispara o mesmo estado). NÃO usa webhook.

    GATE OPT-IN POR LABEL (#484): com `trigger_label` setado (ex.: instância dogfood), o poll NÃO
    toca NENHUM PR do repo-alvo. Era o bug do dogfood: uma 2ª instância despachava `correct` sobre
    um PR HUMANO/de terceiro (o #444) do repo. Em modo gated o PR da própria frota é revisado inline
    no impl; o re-review/correct por polling fica desligado (humano acompanha e mergeia). Vazio =
    reage a tudo (compat c/ arenavalendo)."""
    if trigger_label:
        return
    moment = now()
    debounce = timedelta(seconds=debounce_seconds)
    for repo in repos:
        prs = await github.list_open_prs(repo)
        if not isinstance(prs, Ok):
            continue
        for number, head_sha, author in prs.value:
            if is_bot_author(author):
                continue  # PR de bot de dependência (renovate/dependabot) — fleet não revisa
            # GATE DE CONFLITO (fecha o deadlock do #582): PR `dirty` (conflita com a base) → o
            # motor RESOLVE o conflito ANTES, independente de aprovação. Sem isto, o review bloqueia
            # por conflito (não aprova) e o auto-merge (que resolve) só roda em APROVADO → o PR
            # encalha pra sempre. Idempotente pelo sha; cap (anti-spam). Só com o motor
            # de conflito ligado (resolve_conflicts); senão deixa pro humano. `dirty` → resolve e
            # pula o correct/review DESTE tick (o re-review vem depois, sobre o diff resolvido).
            if resolve_conflicts:
                ms = await github.pr_mergeable_state(PrId.github(repo, number))
                if isinstance(ms, Ok) and ms.value == "dirty":
                    n_conflict = await store.count_runs(tenant, repo, str(number), "conflict")
                    if n_conflict < max_correct:
                        ev = GithubEvent(
                            tenant=tenant, repo=repo, issue_id=str(number), agent="conflict",
                            idempotency_key=f"poll-conflict:{repo}:{number}:{head_sha}",
                        )
                        await store.insert_run_if_absent(ev, moment)
                    elif (tenant, repo, number) not in _correct_cap_warned:
                        _correct_cap_warned.add((tenant, repo, number))
                        _log.warning(
                            "pr_poll: PR %s#%s conflito não resolvido após %s tentativas — humano.",
                            repo, number, n_conflict,
                        )
                    continue  # dirty → resolve o conflito primeiro; não roda correct/review agora
            prev = await store.get_pr_state(tenant, repo, number)
            # checa CI de qualquer PR ESTÁVEL (já visto neste sha) — inclusive os já avaliados, p/
            # pegar a CI que VIRA vermelha DEPOIS do review (resiliência). CI falhou -> antecipa o
            # disparo (não espera o debounce). 1 chamada por PR estável a cada tick (60s): barato.
            ci_failed = False
            if prev is not None and head_sha == prev.last_seen_sha:
                cf = await github.checks_failed(repo, head_sha)
                if isinstance(cf, Err) and (tenant, repo) not in _checks_blind_warned:
                    # erro ao ler checks (403 sem Checks:read, timeout) NÃO é "sem falhas": loga
                    # uma vez p/ o operador saber que o poll está cego p/ CI (falta Checks:read).
                    _checks_blind_warned.add((tenant, repo))
                    _log.warning(
                        "pr_poll: não consigo ler check-runs de %s (%s) — CI invisível p/ o poll; "
                        "confira a permissão `Checks: read` do token. Erro: %s",
                        repo, head_sha[:8], cf.error.message,
                    )
                elif isinstance(cf, Ok):
                    _checks_blind_warned.discard((tenant, repo))  # recuperou → re-arma o aviso
                ci_failed = isinstance(cf, Ok) and cf.value
            decision = decide_pr(number, head_sha, prev, moment, debounce, ci_failed=ci_failed)
            await store.set_pr_state(tenant, repo, number, decision.new_state)
            if decision.dispatch:
                # CAP de tentativas (circuit-breaker, #614): se o fleet já tentou `correct` N vezes
                # neste PR e a CI segue vermelha, PARA de re-enfileirar — era spam que travava
                # (4 correct no mesmo PR). Deixa pro humano; o run fica FAILED e o PR aberto. Conta
                # só tentativas REAIS: falha de infra (worktree/disco) não gasta o cap (#455).
                tentativas = await store.count_correct_attempts(
                    tenant, repo, str(number), infra_markers=NAO_TENTATIVA_SINAIS
                )
                if tentativas >= max_correct:
                    if (tenant, repo, number) not in _correct_cap_warned:
                        _correct_cap_warned.add((tenant, repo, number))
                        _log.warning(
                            "pr_poll: PR %s#%s não corrigiu após %s tentativas de `correct` — "
                            "paro de re-enfileirar (decisão humana).", repo, number, tentativas,
                        )
                    continue
                # re-check de CI (pós-review) usa namespace PRÓPRIO na chave: senão colidiria com o
                # `correct` do review (mesmo sha) e o insert_if_absent deduparia com um run antigo.
                prefixo = "poll-correct-ci" if decision.ci_recheck else "poll-correct"
                ev = GithubEvent(
                    tenant=tenant,
                    repo=repo,
                    issue_id=str(number),
                    agent="correct",
                    idempotency_key=f"{prefixo}:{repo}:{number}:{head_sha}",
                )
                await store.insert_run_if_absent(ev, moment)
