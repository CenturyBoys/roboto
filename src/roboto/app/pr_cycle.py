"""Amarração do ciclo issue→dev→PR→review→correção no fluxo real (D28 + máquina de estados).

Liga as peças: o **motor** edita o repo → **git** (branch/commit/push) → **PR** no GitHub →
**review(≠autor)** sobre o diff → **comentário** → se reprovado, re-implementa com o feedback
(`correction_cycle`). `git`/`github` são portas (fakes no teste; `SubprocessGit`/`GithubAppClient`
no real). Aprovação NÃO mergeia — gate humano (D7).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import re
import socket
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Protocol

from roboto.agents.refiner import IssueDraft
from roboto.agents.review import (
    Finding,
    PullRequest,
    ReviewVerdict,
    check_issue_readiness,
    ci_blocker_finding,
    conflict_blocker_finding,
    montar_review,
    revisar_pr,
)
from roboto.app.approval_gate import make_policy_callback
from roboto.app.autoformat import autoformat
from roboto.app.ccr_models import pin_or_fallback, registered_models
from roboto.app.ci_triage import (
    ACAO_ABRIR_ISSUE,
    ACAO_CORRIGIR,
    acao_ci,
    changed_files_from_diff,
    ci_issue_body,
    triar_ci,
)
from roboto.app.code_intel_brief import code_intel_brief
from roboto.app.code_intel_diag import code_intel_diagnostics
from roboto.app.code_intel_refs import extract_symbols, symbols_directive
from roboto.app.codebase_map import build_codebase_map
from roboto.app.comment_poll import BOT_MARKER
from roboto.app.correction import CycleResult, correction_cycle
from roboto.app.deps import blocked_by, blocking_labels
from roboto.app.engine_loop import guarded_events
from roboto.app.git_ops import GitError, SubprocessGit, resolve_base
from roboto.app.hygiene import guard_disk_precheck
from roboto.app.i18n_assist import apply_i18n_stubs
from roboto.app.infra_signals import NAO_TENTATIVA_SINAIS
from roboto.app.issue_graph import is_done_issue
from roboto.app.jev_guard import assess as assess_risk
from roboto.app.manager import (
    MakeManager,
    manager_prompt,
    manager_takeover_prompt,
    run_manager,
)
from roboto.app.memory import recall_block
from roboto.app.policy import Policy
from roboto.app.provider_errors import classify_provider_error
from roboto.app.related_issues import related_issues_block
from roboto.app.repo_ci import (
    CiResult,
    Runner,
    discover_ci_commands,
    only_docs_changed,
    run_ci,
)
from roboto.app.repo_profile import (
    build_repo_profile,
    read_agents_conventions,
    sample_test_excerpt,
)
from roboto.app.reuse_metric import reuse_stat
from roboto.app.secret_scan import (
    SECRET_PATHS_MARKER,
    Allowlist,
    SecretFinding,
    SecretLeakError,
    scan_diff,
)
from roboto.app.self_heal import heal_missing_deps, named_deps
from roboto.app.service_provision import _docker as _docker_cli
from roboto.app.service_provision import provision, teardown, wait_ready
from roboto.app.session_guard import may_resume, session_config_hash
from roboto.app.session_hub import SessionHub
from roboto.app.target_env import TargetEnv, read_target_env, read_target_services
from roboto.app.task_class import TaskType, classificar_task
from roboto.app.tiering import precisa_forte
from roboto.app.transient import is_transient
from roboto.app.verify import VerifyResult, arquivos_ts, secao_verify, verificar
from roboto.app.verify_gate import (
    VerifyTier,
    canonical_human_label,
    classify,
    human_category,
    needs_human_body,
)
from roboto.app.workspace import ensure_run_worktree, remove_run_worktree
from roboto.engines.auth import bypasses_ccr
from roboto.engines.port import CodingEngine, EngineEventKind, RunSpec
from roboto.issues.forge_urls import pr_url
from roboto.issues.port import Forge, IssueId, PrId, from_github_label
from roboto.llm.decide import Decider
from roboto.llm.port import ModelGateway
from roboto.orchestrator.core import backoff_until
from roboto.orchestrator.model import Error, PrState, Run, RunState
from roboto.orchestrator.store import Store
from roboto.persona import anchor_line
from roboto.result import Err, Ok, Result

_log = logging.getLogger(__name__)
# custo aprox. ($/milhão de tokens) — CONFIGURÁVEL via ROBOTO_COST_PER_MTOK. Default 0.4 (Qwen),
# mas com o motor em Sonnet/OpenRouter o custo é ~10x: subestimar deixa o budget-guard CEGO (o teto
# nunca dispara). Afinar por modelo ativo no cockpit (L). Lido no boot via config→os.environ.
_COST_PER_MTOK = float(os.environ.get("ROBOTO_COST_PER_MTOK", "0.4") or "0.4")
_MAX_RUN_ATTEMPTS = 3  # teto de re-tentativas em erro transitório (B) antes de FAILED terminal
_STALL_RETRY_LIMIT = 1  # motor travado (idle-timeout): quantas re-tentativas AUTOMÁTICAS (decisão do dono)  # noqa: E501


def classificar_retry(exc: BaseException, detalhe: str, attempt: int) -> tuple[bool, str | None]:
    """Decide se um run que falhou deve RE-ENFILEIRAR (auto-retry) ou virar FAILED terminal. Puro
    (sem IO) p/ testar a política sem o daemon. Devolve ``(re_enfileira, categoria)``.

    - STALL do motor (idle-timeout → ``TimeoutError``, cujo ``str()`` é VAZIO): 1 re-tentativa só
      (``_STALL_RETRY_LIMIT``) — cobre o blip transiente do provedor; se travar de novo → terminal
      p/ o humano olhar (o dono não quer queimar token re-tentando uma task que trava sempre).
    - Erro TRANSITÓRIO de provedor (402/429/5xx/overloaded): re-tenta até ``_MAX_RUN_ATTEMPTS``.
    - Qualquer outro (bug/git/PR): terminal.
    """
    nxt = attempt + 1
    if isinstance(exc, TimeoutError):  # watchdog de inatividade (stream do ccr/OpenRouter mudo)
        return (nxt <= _STALL_RETRY_LIMIT, "stall")
    if is_transient(detalhe) and nxt < _MAX_RUN_ATTEMPTS:
        return (True, "provedor")
    return (False, None)


# #455 (GAP 1): frases que sinalizam um no-op DELIBERADO do motor — "olhei e não há nada a mudar"
# (issue já resolvida: pnpm audit já passa, deps já atualizadas). Diferente do no-op SILENCIOSO (o
# motor quebrou e não editou nada, #144): aquele continua FALHA. Match case-insensitive em qualquer
# uma das marcas na ÚLTIMA mensagem do motor (determinístico, sem LLM).
_NOOP_MARKS = (
    "nada a mudar",
    "nada a corrigir",
    "nada para corrigir",
    "já resolvid",
    "já passa",
    "já está limpo",
    "não há o que",
    "não alterei nada",
    "não alterei nenhum arquivo",  # revalidação: "não alterei nenhum arquivo, como a issue pede"
    "não fiz nenhuma alteração",
    "já implementad",  # REVALIDAR: "já implementado em develop" = verificação PASSOU (#455)
    "já está implementad",
    "já consta em",  # "já consta em develop"
    "sem mudança",
    "exit 0",
)


def _deliberate_noop(msgs: list[str]) -> bool:
    """True se a ÚLTIMA mensagem do motor concluir, de propósito, que não havia o que mudar
    (issue já resolvida). Puro/determinístico. Lista vazia → False (no-op silencioso = falha)."""
    if not msgs:
        return False
    ultima = msgs[-1].lower()
    return any(marca in ultima for marca in _NOOP_MARKS)


class DeliberateNoopDone(Exception):
    """#455 (GAP 1): sinaliza que o motor olhou e, DE PROPÓSITO, não havia o que mudar (issue já
    resolvida) — diff vazio + conclusão deliberada. O caller (``process_pr_run_tick``) trata como
    SUCESSO: marca o run DONE, SEM PR, SEM falha. Distinto do no-op silencioso (#144 = FALHA)."""


class GitOps(Protocol):
    async def prepare_branch(self, name: str) -> None: ...
    async def reset_to_base(self, base: str) -> None: ...  # limpa /work p/ a base (isolamento #225)
    async def checkout_remote(self, name: str) -> None: ...  # entra na branch REMOTA do PR (B)
    async def commit_all(self, message: str) -> None: ...
    async def strip_coauthors(self, base: str) -> None: ...  # garante 'sem co-autor' antes do push
    async def push(self, name: str) -> None: ...
    # mensagens dos commits da branch vs base — vira a "história da implementação" no corpo do PR
    async def log_since(self, base: str) -> str: ...
    # diff unificado da branch vs base — alimenta o secret-scan antes do push (H)
    async def diff(self, base: str) -> str: ...
    # reverte os commits de source_branch numa revert_branch nova (recuperação git-first, H)
    async def revert_range(self, base: str, source_branch: str, revert_branch: str) -> bool: ...


async def _guard_secrets(
    git: GitOps,
    base: str,
    *,
    store: Store | None,
    run: Run,
    now: datetime | None,
    allowlist: Allowlist | None = None,
) -> str | None:
    """Gate de segredo (H): varre o diff LOCAL antes do push. Se achar credencial, registra no feed
    e DEVOLVE o resumo (o chamador decide: auto-corrigir ou abortar). O segredo nunca é enviado —
    o push só acontece depois que a varredura volta limpa. Sem vazamento → ``None``.

    ``allowlist`` (gerida pelo humano no cockpit): valores/arquivos PÚBLICOS marcados como seguros
    (ex.: Firebase Web API key) são descartados — não barram o push. ``None`` = sem liberação."""
    leaks = scan_diff(await git.diff(base), allowlist)
    if not leaks:
        return None
    resumo = "; ".join(f"{leak.pattern} [{leak.redacted}]" for leak in leaks)
    # caminhos distintos dos findings (um PATH não é segredo — é seguro surfar/persistir). Permitem
    # ao humano liberar o falso-positivo POR CAMINHO (#455) e à UI mostrar o(s) arquivo(s).
    paths = _secret_paths(leaks)
    if store is not None and now is not None:
        onde = f" em {', '.join(paths)}" if paths else ""
        await store.append_session_event(
            run.tenant, run.id, "message", now,
            # o marcador SECRET_PATHS=... (fim da linha) é parseável pelo run-detail p/ devolver os
            # caminhos à UI sem nova coluna/migração; o segredo em si NUNCA entra aqui.
            text=(
                f"🔒 secret-scan bloqueou o push: possível segredo no diff — {resumo}{onde}."
                + (f" {SECRET_PATHS_MARKER}{','.join(paths)}" if paths else "")
            ),
            author="system",
        )
    return resumo


def _secret_paths(leaks: list[SecretFinding]) -> list[str]:
    """Caminhos DISTINTOS (em ordem) dos findings — ignora os vazios. Seguro: path ≠ segredo."""
    out: list[str] = []
    for leak in leaks:
        if leak.path and leak.path not in out:
            out.append(leak.path)
    return out


# tentativas de AUTO-CORREÇÃO de segredo (H): o motor recebe o bloqueio e troca o literal por
# placeholder/env; re-escaneia. Esgotou → aborta (SecretLeakError = último recurso).
_SECRET_FIX_ATTEMPTS = 2


def _secret_fix_prompt(resumo: str) -> str:
    return (
        "O secret-scan BLOQUEOU o push: o diff contém algo com cara de segredo/credencial — "
        f"{resumo}. NÃO é permitido versionar segredo, nem de exemplo. Corrija AGORA: substitua o "
        "literal por um PLACEHOLDER claramente falso (ex.: 'xxx.yyy.zzz', 'REDACTED') ou leia de "
        "variável de ambiente/fixture. Mantenha o resto da implementação. Em teste de "
        "redação, um token FAKE serve igual. Edite os arquivos e pare (não faça commit nem push)."
    )


_DIAG_FIX_ATTEMPTS = 2  # correções harness-driven por diagnostics do code-intel (#226)
# extensões p/ inferir a linguagem no validate_build (suporta ts/js/py/rust/csharp/dart). Ampliar
# p/ inferência pelo tipo do repo (go, etc.) é follow-up (#227).
_DIAG_EXTS = (".ts", ".tsx", ".js", ".jsx", ".py", ".rs", ".cs", ".dart")


def _diag_fix_prompt(diag: str) -> str:
    return (
        "O build AINDA tem erros (diagnostics do code-intel, no disco). Corrija EXATAMENTE estes — "
        "não chute, não reescreva o que já está certo:\n\n"
        f"{diag}\n\n"
        "Edite os arquivos e pare (não faça commit nem push)."
    )


_HOOK_FIX_ATTEMPTS = 2  # correções harness-driven quando um hook de pre-commit barra o commit
# prettier é determinístico: re-formata a CADA barrada (não só 1×). O motor pode criar arquivos
# novos entre tentativas (ex.: locales i18n) que o pre-commit `prettier --check` então rejeita;
# formatar à mão não casa com o prettier → tem de re-rodar o formatador, não devolver ao modelo.
_FMT_FIX_ATTEMPTS = 3


# porta de CI LOCAL (lint/typecheck/test) ANTES do push: bound de auto-correção. O fleet abria PR
# que o CI reprovava (lint `no-explicit-any`) porque NÃO rodava a porta do repo localmente — a saída
# vermelha chegava invisível ao operador. Agora roda a MESMA porta e devolve o vermelho ao motor.
_LOCAL_CI_FIX_ATTEMPTS = 3
_DOC_GATE_ATTEMPTS = 2  # tentativas do motor adicionar doc quando o repo impõe doc-in-sync (#485)


def _doc_gate_prompt(hint: str) -> str:
    """Prompt do gate de doc-in-sync (#485): o motor mudou código mas NÃO a doc, e o repo EXIGE —
    volta p/ adicionar a doc (o doc-guard do repo reprovaria o PR). Determinístico no harness."""
    return (
        "Você mudou CÓDIGO mas NÃO atualizou a DOCUMENTAÇÃO — e este repo EXIGE doc-in-sync "
        "(o CI tem um doc-guard que REPROVA um PR com código sem doc). Atualize a doc AGORA, no "
        f"mesmo worktree: {hint} Toque o doc relevante (docs/, README, AGENTS) refletindo a sua "
        "mudança — basta o que o gate exige, sem inventar doc demais. NÃO abra PR nem rode git."
    )


# TS `noUncheckedIndexedAccess`: acessar índice de array/record vira `T | undefined`. Modelos de
# código menores escrevem o swap do algoritmo e erram ISSO (A/B T1: qwen E glm travaram no MESMO
# ponto). Assinatura do erro: TS2322 "Type 'X | undefined' is not assignable to type 'X'".
_TS_INDEX_UNDEF = re.compile(
    r"TS2322.*?Type '([^']+?) \| undefined' is not assignable to type '\1'", re.DOTALL,
)


def ts_index_safety_hint(red: str) -> str:
    """Dica DETERMINÍSTICA p/ o erro de índice sob `noUncheckedIndexedAccess` (vazio se não casa).
    O harness injeta o conhecimento que o modelo pequeno não tem — determinismo-primeiro."""
    if not _TS_INDEX_UNDEF.search(red or ""):
        return ""
    return (
        "\n\nDICA (o tsconfig tem `noUncheckedIndexedAccess: true`): acessar um índice de "
        "array/record — `arr[i]` — tem tipo `T | undefined`, NÃO `T`. É a causa do erro. Ao trocar/"
        "atribuir elementos, capture em const e trate o `undefined`. Ex. de swap seguro:\n"
        "    const a = arr[i]; const b = arr[j];\n"
        "    if (a === undefined || b === undefined) throw new Error('índice fora do range');\n"
        "    arr[i] = b; arr[j] = a;\n"
        "NÃO deixe `arr[i]` cru onde se espera `T`, e não ponha `!` só em um lado do swap."
    )


def _ci_fix_prompt(which: str, red: str) -> str:
    return (
        f"A verificação LOCAL `{which}` (A MESMA que o CI do repo aplica) REPROVOU — se eu abrir o "
        "PR assim, o CI fica vermelho. Corrija EXATAMENTE estes erros (não reescreva o que já "
        f"passa):\n\n{red}\n\n"
        "Edite os arquivos e pare (não faça commit nem push)."
        + ts_index_safety_hint(red)
    )


def _hook_fix_prompt(saida: str) -> str:
    return (
        "O COMMIT foi BLOQUEADO por um hook de pre-commit do repo (regra do projeto, INEGOCIÁVEL). "
        "Abaixo a saída do hook — faça EXATAMENTE o que ele exige (ex.: criar/atualizar o doc da "
        "rota/comportamento novo no MESMO commit, corrigir lint/i18n/tipo), sem mexer no que já "
        "está certo:\n\n"
        f"{saida}\n\n"
        "Edite os arquivos necessários e pare (NÃO faça commit nem push — o harness re-tenta)."
    )


async def resilient_commit(
    *,
    git: GitOps,
    workdir: str,
    message: str,
    hook_turn: Callable[[str, str | None], Awaitable[None]],
    modelo_base: str,
    modelo_fin: str,
    modelo_forte: str,
    baseline_red: str = "",
    store: Store | None,
    run: Run,
    now: datetime | None,
) -> None:
    """Commita resiliente ao pre-commit hook do repo-alvo (determinismo 1º, depois motor).

    Fonte ÚNICA usada pelo ciclo de impl E pela correção (process_correct_tick) — antes a correção
    só tratava `prettier` e doc-sync/i18n morriam secos (#455: PR #652 barrava no doc-sync e falhava
    sem nunca pedir o doc ao motor). Escada: prettier → autoformat; i18n → stub determinístico;
    QUALQUER outro hook (doc-sync/lint/tipo) → devolve a saída ao motor p/ corrigir e re-tenta
    (bounded), com degrau p/ o MODELO FORTE; esgotou → escala LIMPO p/ humano e propaga o GitError.

    `hook_turn(prompt, model)` roda UM turno do motor (edita o repo + alimenta o feed); injetado p/
    o helper não saber como cada caller dirige o motor. `baseline_red` != "" = o hook já falhava na
    base (dívida do repo) → a nota de escalada diz que não é culpa da mudança.
    """
    formatados = await autoformat(workdir)  # motor esquece de formatar; formata antes do 1º commit
    if formatados and store is not None and now is not None:
        await store.append_session_event(
            run.tenant, run.id, "message", now,
            text=f"🎨 auto-format: {len(formatados)} arquivo(s) formatado(s) antes do commit.",
        )
    fmt_tries = hook_tries = i18n_tries = 0
    escalado = False  # degrau (#242): 1 turno no modelo forte se o base travar
    while True:
        try:
            await git.commit_all(message)
            return
        except GitError as _exc:
            low = str(_exc).lower()
            if ("prettier" in low or "code style" in low) and fmt_tries < _FMT_FIX_ATTEMPTS:
                fmt_tries += 1
                refmt = await autoformat(workdir)
                if refmt and store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text=f"🎨 commit barrado por formatação → reformatei {len(refmt)}.",
                    )
                continue
            # i18n DETERMINÍSTICO (#247): o check:i18n ENTREGA a chave exata faltando — o harness a
            # stuba nos locales (imune ao drift do modelo). Antes do motor (determinismo 1º). 1×.
            if "i18n" in low and i18n_tries < 1:
                i18n_tries += 1
                stubbed = apply_i18n_stubs(workdir, str(_exc))
                if stubbed and store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text=f"🌐 i18n: stub determinístico de {len(stubbed)} chave(s) "
                             "(revise as traduções no PR).",
                    )
                if stubbed:
                    await autoformat(workdir)
                    continue
            if hook_tries < _HOOK_FIX_ATTEMPTS:
                hook_tries += 1
                if store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text=f"↻ commit barrado por hook → motor corrige (try {hook_tries}).",
                    )
                await hook_turn(_hook_fix_prompt(str(_exc)), modelo_fin)
                await autoformat(workdir)  # motor pode ter criado locales → reformata pré-commit
                continue
            # DEGRAU (#242): base esgotou o hook → 1 turno com o MODELO FORTE antes de desistir.
            if modelo_forte and modelo_base != modelo_forte and not escalado:
                escalado = True
                if store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text="⚡ hook não cedeu no modelo base → escalando p/ o MODELO FORTE.",
                    )
                await hook_turn(_hook_fix_prompt(str(_exc)), modelo_forte)
                await autoformat(workdir)
                continue
            # não-mecânico (i18n/doc-sync) não cedeu nem no forte → escala LIMPO p/ humano.
            if store is not None and now is not None:
                extra = (
                    " NOTA: este hook JÁ estava vermelho na BASE (dívida pré-existente do "
                    "repo) — precisa de LIMPEZA do repo, não é a sua mudança."
                    if baseline_red else ""
                )
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text=(f"🚩 hook de pre-commit não passou após {_HOOK_FIX_ATTEMPTS} "
                          f"tentativas (não é mecânico). Precisa de humano.{extra}"),
                )
                if run.origin_chat_id:
                    await store.enqueue_effect(
                        run.tenant, run.id, "telegram_notify",
                        {"chat_id": run.origin_chat_id,
                         "text": f"🚩 #{run.issue_id}: hook de pre-commit (i18n/doc-sync) "
                                 f"não passou após {_HOOK_FIX_ATTEMPTS} tentativas — humano."},
                        f"hookfail:{run.id}", now,
                    )
            raise  # esgotou as tentativas → propaga (FAILED), agora com sinal claro p/ humano


def _should_polish_minors(
    *, aprovado: bool, close_minors: bool, n_minores: int,
    minor_done: bool, review_calls: int, max_attempts: int,
) -> bool:
    """Decide a passada BOUNDED de polimento dos MENORES (ROBOTO_CLOSE_MINORS). Puro/testável.

    SÓ poli se: review APROVOU (0 bloqueador) + toggle ligado + há menores + ainda não poliu (1 só)
    + há orçamento de tentativa (`review_calls < max_attempts`). O guard de orçamento garante que
    SEMPRE sobra uma volta p/ ACEITAR — menor NUNCA falha/bloqueia o run (é só polimento)."""
    return (
        aprovado and close_minors and n_minores > 0
        and not minor_done and review_calls < max_attempts
    )


_NEEDS_HUMAN_MARK = "<!-- roboto:needs-human -->"


async def route_human_blockers(
    findings: list[Finding], issues: list[str], aprovado: bool, *,
    github: Forge, store: Store | None, run: Run, pr_number: int, now: datetime | None,
) -> tuple[bool, list[str]]:
    """GATE DE VERIFICABILIDADE (rede de segurança, Verifier's Law) — usado no impl E no correct.
    Separa o bloqueador que o fleet VERIFICA (código/esforço → ficam no loop) do IRREDUTÍVEL
    (humano: device físico, QA manual, decisão de produto → vira issue needs-human e NÃO barra o PR
    verificável). Idempotente pela marca no PR. Devolve (aprovado_sem_humano, issues_sem_humano)."""
    humano = {
        f for f in findings
        if f.severidade == "bloqueador"
        and classify(f"{f.titulo} {f.recomendacao}") is VerifyTier.HUMANO
    }
    if not humano:
        return aprovado, issues
    aprov = not any(f.severidade == "bloqueador" and f not in humano for f in findings)
    filtrado = [
        i for f, i in zip(findings, issues, strict=True)
        if not (f.severidade == "bloqueador" and f in humano)
    ]
    coms = await github.get_pr_comments(PrId.github(run.repo, pr_number))
    ja_criou = isinstance(coms, Ok) and any(_NEEDS_HUMAN_MARK in c for c in coms.value)
    if not ja_criou:
        origem = int(run.issue_id) if run.issue_id.isdigit() else 0
        txt = [f"{f.titulo} — {f.recomendacao}" for f in humano]
        # CATEGORIA do irredutível (device/qa/produto/ux) → converge numa issue CANÔNICA por tipo.
        categoria = human_category(" ".join(f"{f.titulo} {f.recomendacao}" for f in humano))
        label = canonical_human_label(categoria)
        canon = await _canonical_needs_human(github, run.repo, label)
        if canon is not None:
            # JÁ EXISTE a canônica (ex.: #439) → NÃO duplica: aponta o PR e a origem pra ela.
            await github.comment(
                IssueId.github(run.repo, canon),
                f"🔁 PR #{pr_number} (origem #{run.issue_id}) também aguarda este irredutível "
                f"({categoria}):\n" + "\n".join(f"- {t}" for t in txt),
            )
            pr_msg = (
                _NEEDS_HUMAN_MARK + f"\n🧑‍💼 {len(humano)} bloqueador(es) irredutível(is) "
                f"({categoria}) → converge na needs-human canônica #{canon}; sigo no verificável."
            )
            ev_msg = (
                f"🔁 {len(humano)} irredutível(is) ({categoria}) → convergiram na #{canon} "
                "(sem duplicar); sigo com o verificável."
            )
        else:
            # PRIMEIRA da categoria → cria e MARCA como canônica (próximas convergem aqui).
            novo = await github.create_issue(
                run.repo, f"[needs-human] #{run.issue_id}: {next(iter(humano)).titulo}"[:70],
                needs_human_body(origem, txt),
            )
            if isinstance(novo, Ok):
                await github.add_label(novo.value.id, label)
            pr_msg = (
                _NEEDS_HUMAN_MARK + f"\n🧑‍💼 {len(humano)} bloqueador(es) irredutível(is) "
                "(device físico/QA manual/decisão) → abri issue **needs-human**; "
                "sigo no verificável."
            )
            ev_msg = (
                f"🧑‍💼 {len(humano)} bloqueador(es) IRREDUTÍVEL(is) → needs-human; "
                "sigo com o verificável."
            )
        await github.comment_pr(PrId.github(run.repo, pr_number), pr_msg)
        if store is not None and now is not None:
            await store.append_session_event(
                run.tenant, run.id, "message", now, text=ev_msg, author="system",
            )
    return aprov, filtrado


async def _canonical_needs_human(
    github: Forge, repo: str, label: str
) -> int | None:
    """Nº da issue canônica ABERTA de uma categoria de needs-human (marcada por ``label``), ou
    None. CONVERGÊNCIA do dedup: achando-a, o harness aponta pra ela em vez de criar outra."""
    got = await github.list_open_issues_full(repo, limit=100)
    if not isinstance(got, Ok):
        return None
    for issue in got.value:
        if label in issue.labels:
            return issue.id.number
    return None


async def run_pr_cycle(
    *,
    engine: CodingEngine,
    gateway: ModelGateway,
    github: Forge,
    git: GitOps,
    run: Run,
    workdir: str,
    reviewer: str,
    base: str = "main",
    max_attempts: int = 3,
    store: Store | None = None,
    now: datetime | None = None,
    allow_secret: bool = False,  # override humano (H): libera o push mesmo com secret-scan positivo
    secret_allowlist: Allowlist | None = None,  # allowlist humana do secret-scan (H, #455): público
    persona: str = "",  # âncora de papel opcional (A/B atrás de flag) — ver roboto/persona.py
    engine_model: str = "",  # modelo do motor POR-REPO (#331 p2); "" = modelo global do engine
    decider: Decider | None = None,  # Jev degrau-2 do tier (#242): promove o que o keyword perdeu
    ci_runner: Runner | None = None,  # executor da porta de CI local (teste); None = subprocess
    make_manager: MakeManager | None = None,  # escada worker→gerente→humano (fatia 1, #322)
    forge: str = "github",  # URL de display por forge (Q6); default = github (byte-idêntico)
    forge_host: str = "",  # host self-hosted/Enterprise da URL de display (Q6); "" = default
) -> CycleResult:
    branch = f"roboto/run-{run.id}"
    # título/corpo do PR seguem a ISSUE (não "run 1: 107"): título = título da issue; corpo linka
    # `Closes #N` — alinha com a convenção do repo. Injeta o CORPO no prompt (requisitos) — senão o
    # motor só vê o número e se perde. Falha graciosa se o GitHub não responder.
    contexto = ""
    pr_title = f"issue #{run.issue_id}"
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
            issue_title, issue_body = got.value.title, got.value.body
            pr_title = issue_title.strip() or pr_title
            contexto = f"\n\nTítulo: {issue_title}\nRequisitos (corpo da issue):\n{issue_body}\n"
            # issues relacionadas (#N no corpo: dependência/épico): o harness LÊ e injeta o contexto
            # delas — o coder não precisa (nem deve) ir editar outras issues p/ se situar.
            related = await related_issues_block(
                run.repo, issue_body, _fetch_issue, self_id=int(run.issue_id)
            )
            if related:
                contexto += "\n" + related + "\n"
    title = pr_title
    closes = f"Closes #{run.issue_id}" if run.issue_id.isdigit() else ""

    # right-sizing do motor por CLASSE de tarefa (D/F, determinístico): tarefa grande/arquitetural
    # roda no tier FORTE (ROBOTO_STRONG_MODEL, default Sonnet); pequena fica no motor barato (qwen,
    # modelo "" = default do ccr). Classificador em app/tiering.py — não é decisão de LLM.
    # degrau-1 determinístico + degrau-2 Jev (se houver decider): o Jev só PROMOVE base→forte uma
    # issue de escopo amplo que o keyword não pegou; nunca rebaixa. Sem decider = só determinístico.
    decisao_tier = await precisa_forte(pr_title, contexto or run.issue_id, decider=decider)
    # id no formato "provider,model": o ccr IGNORA o model do cliente e roteia pela config, MENOS
    # quando vem com a sintaxe de override "provider,model" — aí usa esse (validado no PoC).
    modelo_forte = os.environ.get("ROBOTO_STRONG_MODEL", "openrouter,anthropic/claude-sonnet-4.6")
    # guard (determinismo-primeiro): se o id forte não está registrado no ccr, ele responde
    # `unrecognized_model` e o run morre em ~3s SEM motivo (run #1039). Validamos ANTES e caímos no
    # base; gravamos o porquê no feed p/ o operador não ver só "failed". Fail-open se o ccr não lê.
    # EXCETO conta de motor (assinatura/API direta, ex.: "max,sonnet"): bypassa o ccr → o guard do
    # ccr não se aplica (senão cairia pro OpenRouter achando o modelo inválido — bug da assinatura).
    _mf_reason: str | None = None
    if not bypasses_ccr(modelo_forte, getattr(engine, "_accounts", {})):
        modelo_forte, _mf_reason = pin_or_fallback(modelo_forte, registered=registered_models())
    if _mf_reason:
        print(f"[tier] {_mf_reason}")
        if store is not None and now is not None:
            await store.append_session_event(
                run.tenant, run.id, "message", now, text="⚠️ " + _mf_reason,
            )
    # fallback do MOTOR nunca silencioso (#455): o modelo BASE do motor = engine_model por-repo, ou
    # o modelo próprio do motor (ROBOTO_ENGINE_MODEL via spec.model vazio). Se o operador PÔS um
    # prefixo (``max,sonnet`` → quer a conta de assinatura) mas ele NÃO resolve numa conta de motor
    # (prefixo errado OU vazio após a vírgula, ``max,``), o run vai pro ccr (OpenRouter/qwen) em vez
    # da assinatura — em silêncio, só o banco contava. Grava ⚠️ no feed (não muda o roteamento).
    _accounts_eng = getattr(engine, "_accounts", {})
    _modelo_base = engine_model or getattr(engine, "_model", "") or ""
    if "," in _modelo_base and not bypasses_ccr(_modelo_base, _accounts_eng):
        _em_reason = (
            f"modelo do motor '{_modelo_base}' não aponta para uma conta de assinatura válida — "
            "a implementação vai pro gateway (OpenRouter/qwen), não para a assinatura. "
            "Confira a conta no card 'Contas e modelos'."
        )
        print(f"[tier] {_em_reason}")
        if store is not None and now is not None:
            await store.append_session_event(
                run.tenant, run.id, "message", now, text="⚠️ " + _em_reason,
            )
    # forte-UPFRONT desligado por default (#242): o grosso começa no BASE barato e o DEGRAU só sobe
    # pro forte QUANDO TRAVA — forte vira resgate RARO, não a task toda (exec #88/#93 inteiros no
    # forte = 315k/261k). Ligue ROBOTO_FORTE_UPFRONT=1 p/ começar grande direto no forte.
    _upf = os.environ.get("ROBOTO_FORTE_UPFRONT", "0").lower()
    forte_upfront = _upf not in ("0", "off", "false", "no")
    _usa_forte = forte_upfront and decisao_tier.forte and bool(modelo_forte)
    # BASE = modelo do motor POR-REPO (#331 p2) se houver; senão "" → cai no modelo global do engine
    # (self._model via spec.model vazio). O forte-upfront ainda tem precedência quando ligado.
    modelo_do_motor = modelo_forte if _usa_forte else engine_model
    # forte na FINALIZAÇÃO (#242, proativo): rascunho no BASE, mas diag/hook/correção no FORTE (a
    # ideia do dono: o base escreve, o forte FECHA a parte chata — i18n/review). Trigger = turnos
    # pós-rascunho. ROBOTO_FORTE_FINALIZE=1. Default off = reativo (só escala ao travar). A/B.
    _fin = os.environ.get("ROBOTO_FORTE_FINALIZE", "0").lower() not in ("0", "off", "false", "no")
    modelo_fin = modelo_forte if (_fin and modelo_forte) else modelo_do_motor
    print(
        f"[tier] forte={decisao_tier.forte} upfront={forte_upfront} finalize={_fin} "
        f"modelo={modelo_do_motor or '(base/qwen-coder)'} — {decisao_tier.motivo}"
    )

    async def build_pr_body() -> str:
        # corpo do PR = objetivo da issue + a HISTÓRIA da implementação (assuntos dos commits que o
        # motor escreveu). Montado DEPOIS dos commits, pra o log existir. Conta o que foi feito.
        story = ""
        try:
            story = (await git.log_since(base)).strip()
        except Exception:  # noqa: BLE001 — log é best-effort; corpo degrada p/ só o objetivo
            story = ""
        parts = [p for p in (closes, f"## Objetivo\n{pr_title}") if p]
        if story:
            parts.append(f"## O que foi feito\n{story}")
        verify_md = await _verify_section()
        if verify_md:
            parts.append(verify_md)
        risk_md = await _risk_section()
        if risk_md:
            parts.append(risk_md)
        # CODEOWNERS do repo (agnosticismo): sugere quem revisa (o merge costuma exigir o dono) —
        # o fleet não impõe seus revisores, aponta os que o repo declara.
        from roboto.app.repo_discovery import (
            discover_codeowners,
            discover_pr_template,
            fetch_required_checks,
        )
        owners = discover_codeowners(workdir)
        if owners:
            parts.append("## Revisão (CODEOWNERS do repo)\n" + " ".join(owners[:10]))
        # BRANCH PROTECTION: o que o merge EXIGE (checks obrigatórios) — informativo p/ o humano.
        req = await fetch_required_checks(run.repo, base)
        if req:
            parts.append("## Merge exige (branch protection)\n" + ", ".join(f"`{c}`" for c in req))
        # PR TEMPLATE do repo (agnosticismo): se o repo versiona um PULL_REQUEST_TEMPLATE, inclui-o
        # pro PR seguir o checklist que o time espera (não impõe o formato do roboto).
        tpl = discover_pr_template(workdir)
        if tpl:
            parts.append(f"## Checklist do repo (PULL_REQUEST_TEMPLATE)\n{tpl}")
        parts.append(f"_Gerado pelo fleet roboto (run {run.id}). Revisar antes do merge._")
        return "\n\n".join(parts)

    async def _risk_section() -> str:
        # risco determinístico (jev-guard, H): arquivos tocados + FRAGMENTAÇÃO do diff (preditor de
        # dificuldade #1, pesquisa 2608.18280). Só surfa médio/alto — não polui PR trivial e NÃO
        # bloqueia (o gate segue sendo o merge humano).
        from roboto.app.jev_guard import assess_diff
        try:
            diff_txt = await git.diff(base)  # type: ignore[attr-defined]
            risk = assess_diff(diff_txt)
        except Exception:  # noqa: BLE001 — best-effort (fallback p/ arquivos se o diff falhar)
            try:
                risk = assess_risk(await git.changed_files(base))  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                return ""
        if risk.level == "baixo":
            return ""
        emoji = "🔴" if risk.level == "alto" else "🟡"
        motivos = "".join(f"\n- {r}" for r in risk.reasons)
        return (
            f"## {emoji} Risco: {risk.level}{motivos}\n\n"
            "_Risco determinístico (jev-guard) pelos arquivos tocados — olhe com atenção no merge._"
        )

    verify_cache: dict[str, VerifyResult] = {}  # último resultado do verify (reusado no review)

    async def _run_verify() -> VerifyResult | None:
        # verify determinístico (code-intel/tsgo, sem script): erros de tipo introduzidos vs a base.
        # Best-effort — nunca derruba o ciclo. Cacheia p/ o review reusar (ideia 1) sem recomputar.
        try:
            changed = arquivos_ts(await git.changed_files(base))  # type: ignore[attr-defined]
            if not changed:
                res = VerifyResult(True, [])
            else:
                pares = [(f, await git.show(f"origin/{base}", f)) for f in changed]  # type: ignore[attr-defined]
                cmd = os.environ.get("ROBOTO_CODE_INTEL_CMD", "code-intel-mcp")
                res = await asyncio.to_thread(verificar, workdir, pares, cmd=cmd)
            verify_cache["last"] = res
            return res
        except Exception:  # noqa: BLE001 — verify é best-effort
            return None

    async def _verify_section() -> str:
        res = await _run_verify()
        # (1) só anota quando o verify é CONFIÁVEL (disponivel); senão pula — não polui o PR com
        # falso positivo (ex.: tsconfig do monorepo não resolvido pelo code-intel).
        return secao_verify(res) if (res is not None and res.disponivel) else ""
    # perfil do repo (como OPERAR: pm, monorepo, test/lint, deps já instaladas) — pro motor rodar
    # os checks como um dev, sem flailar em "como rodar teste" / sem gambiarra de .cjs.
    profile = build_repo_profile(workdir)
    profile_block = f"\n{profile}\n" if profile else ""
    # teste-exemplo (G/#224): mostra o PADRÃO de teste do repo pra o motor NÃO redescobrir "como os
    # testes são feitos" (medido no feed: gastava turno explorando). Determinístico, best-effort.
    test_sample = sample_test_excerpt(workdir, hints=f"{pr_title} {contexto}")
    test_block = f"\n{test_sample}\n" if test_sample else ""
    # code-intel brief (F): injeta o catálogo de tools semânticas (puxado do PRÓPRIO MCP server) +
    # mapa do repo, pra o motor navegar/editar com code-intel em vez de grep/sed/Read (medido: ele
    # subusa). Best-effort e gated pelo mesmo flag do MCP do motor; server mudo → "".
    ci_block = ""
    if os.environ.get("ROBOTO_CODE_INTEL", "1") not in ("0", "false", "no"):
        ci_cmd = os.environ.get("ROBOTO_CODE_INTEL_CMD", "code-intel-mcp")
        brief = await asyncio.to_thread(code_intel_brief, workdir, cmd=ci_cmd)
        ci_block = f"\n{brief}\n" if brief else ""
    # #223: extrai os símbolos prováveis da issue e MANDA o motor rodar code-intel NELES antes de
    # editar (determinístico) — ataca o subuso de code-intel nos alvos (import órfão do #310).
    symbols_block = ""
    if os.environ.get("ROBOTO_CODE_INTEL", "1") not in ("0", "false", "no"):
        _directive = symbols_directive(extract_symbols(contexto))
        symbols_block = f"\n{_directive}\n" if _directive else ""
    # MAPA DO REPO (Ponytail, determinismo 1º): injeta o que JÁ existe (1 linha/dir) p/ o degrau
    # "reuse" da escada agir SEM gastar token de busca. Fail-open; ROBOTO_CODEBASE_MAP=0 desliga.
    map_block = ""
    if os.environ.get("ROBOTO_CODEBASE_MAP", "1") not in ("0", "false", "no"):
        _mapa = build_codebase_map(workdir)
        map_block = f"\n{_mapa}\n" if _mapa else ""
    # convenções do repo-alvo (E, determinismo primeiro): o harness LÊ o AGENTS.md e injeta — não
    # manda o motor "ler sozinho" (gasta token F e pode ignorar). Capado pelo orçamento de token.
    conventions = read_agents_conventions(workdir)
    conventions_block = f"\n{conventions}\n" if conventions else ""
    # SKILLS do repo-alvo (P0.3/#455): o Claude Code as descobre NATIVO pelo cwd (`.claude/skills`)
    # — não injeta (progressive disclosure poupa token). Motor SEM discovery (aider/codex) ficaria
    # cego: pra ele o harness DESCOBRE e ANUNCIA as skills no prompt (precedência repo > roboto).
    skills_block = ""
    if engine.engine != "claude_code":
        from roboto.app.repo_discovery import discover_repo_skills, skills_prompt_block
        _sk = skills_prompt_block(discover_repo_skills(workdir))
        skills_block = f"\n{_sk}\n" if _sk else ""
    # DOC POLICY descoberta (P0 agnosticismo): se o repo IMPÕE doc (gate doc-sync/skill), o prompt
    # manda SEGUIR a doc do repo; senão mantém a política enxuta. Antes era cravado "não precisa de
    # doc / não cace convenção" (regra §5 do PRÓPRIO roboto) — conflitava com o doc-sync do alvo.
    from roboto.app.repo_discovery import discover_doc_policy, doc_in_sync_missing
    doc_policy = discover_doc_policy(workdir)
    doc_policy_hint = doc_policy.hint
    # STACK poliglota + RELEASE descobertos (agnosticismo): repo não-JS ganha o perfil de stack (o
    # repo_profile é JS-only); se o repo usa release-please/changesets/semantic-release/skill, avisa
    # o motor p/ NÃO editar version/CHANGELOG/tags à mão (é da ferramenta do repo).
    from roboto.app.repo_discovery import discover_release, polyglot_profile_block
    _poly = polyglot_profile_block(workdir)
    _rel = discover_release(workdir).hint
    extra_block = "".join(f"\n{b}\n" for b in (_poly, _rel) if b)
    # second brain (G): o harness recalla decisões/fatos relevantes e injeta — continuidade entre
    # runs sem sessão gigante. Recall determinístico (FTS/overlap), capado por orçamento (F).
    memory = await recall_block(store, run.tenant, f"{pr_title} {contexto}") if store else ""
    memory_block = (
        f"\nMEMÓRIA RELEVANTE (second brain — decisões/fatos anteriores):\n{memory}\n"
        if memory
        else ""
    )
    # aprendizado entre TENTATIVAS (B/G): no retry (mesmo run, attempt>0) o motor nasce fresco e
    # poderia recair no mesmo erro. Injeta o MOTIVO da última falha — lido do feed da própria
    # execução (determinístico) — pra ele já começar evitando a causa.
    aprendizado_block = ""
    if store is not None and run.attempt > 0:
        hist = await store.session_events(run.id, 0, 500)
        motivos = [
            e.text for e in hist
            if e.text.startswith("⚠️ execução falhou") or "secret-scan" in e.text.lower()
        ]
        if motivos:
            aprendizado_block = (
                "\nAPRENDIZADO DA TENTATIVA ANTERIOR (esta issue JÁ falhou — NÃO repita a causa):\n"
                f"{motivos[-1]}\n"
                "Já comece evitando isso: se foi secret-scan, use placeholder/env desde o início; "
                "se foi review/checks, atenda o apontamento antes de concluir.\n"
            )
    base_prompt = (
        f"{anchor_line(persona)}"
        f"Implement issue {run.issue_id} in repo {run.repo} (cwd {workdir}).{contexto}"
        f"{profile_block}{test_block}{ci_block}{symbols_block}{map_block}"
        f"{conventions_block}{skills_block}{extra_block}{memory_block}{aprendizado_block}\n"
        "MINIMAL SCOPE: deliver ONLY what the issue's Acceptance Criteria ask — nothing more. Do "
        "NOT create extra docs/files (e.g. a breakdown or epic 'update'), do NOT edit the epic nor "
        "other issues, do NOT touch unrelated code, do NOT commit lockfile/deps unless the issue "
        "requires. If you spot FUTURE work (split the epic, open sub-issues), only MENTION it at "
        "the end — do NOT create a file or issue on your own. "
        "SMALLEST COMPLETE CHANGE (lazy senior — take the 1st option that FULLY solves): "
        "(1) does it need to exist? skip feature/option/flexibility nobody asked for; (2) already "
        "in this repo (helper/component/service/pattern)? reuse it the way the surrounding code "
        "does; (3) stdlib/platform solves it? use it; (4) an installed dependency? use it — NEVER "
        "add a dep for a few lines; (5) fits in 1 readable line? one line; (6) otherwise the "
        "minimum that works. Deletion > addition. Lazy in the SOLUTION, never in the CHANGE — "
        "finish the callers/tests/fixtures you break. NEVER cut: validation at trust boundaries, "
        "error "
        "handling that prevents data loss, security, accessibility, nor anything the issue asked "
        "for. Non-trivial logic (branch/loop/parser/money/security) ships with 1 small test. "
        "A deliberate shortcut that cuts a real corner → a `shortcut: <limit>, <when to revisit>` "
        "comment on the line (the review treats that as a decision, not a bug). "
        f"Follow AGENTS.md. {doc_policy_hint} "
        "Do ONE quick self-check: lint/typecheck + the TEST of the file(s) you changed (e.g. "
        "`vitest run <path-to-your-test>`). If it passes, great; if the environment won't let it "
        "run (infra/DB missing, slowness) or a PRE-EXISTING test fails on infra, do NOT insist — "
        "FINISH and leave the files ready (avoids blowing the turn limit). Do NOT run the whole "
        "suite (`pnpm test`). Final validation is the harness verify (types) + the PR CI (full "
        "suite with infra). "
        "Do NOT open a PR, do NOT run `git push`, `gh pr create`, nor the GitHub PR API — the "
        "FLEET does that for you (commit + push + PR). Just IMPLEMENT and leave the files ready; "
        "opening a PR here creates a DUPLICATE PR. NEVER run `git stash`, `git reset`, `git "
        "checkout -- `, "
        "nor `git clean` — it DISCARDS your work (exec #88 lost everything in a stash). To check "
        "if a failure is pre-existing, read git log/blame; don't touch the tree. "
        "TOKEN ECONOMY (F) — MANDATORY navigation rule: to DISCOVER where something is, who uses a "
        "symbol, or what breaks when you change it, ALWAYS use the code-intel tools "
        "(mcp__code-intel__find_symbol, find_references, document_symbols, blast_radius) and "
        "ripgrep for literal text — NEVER read a whole file with Read just to 'search'. Read is "
        "allowed only on the exact snippet code-intel already located. To edit a symbol "
        "(rename/move/change body), prefer the code-intel tools "
        "(rename_symbol/replace_symbol_body) over sed/regex. If you need a symbol and did NOT call "
        "code-intel first, you're doing it wrong."
    )
    state: dict[str, int] = {}  # guarda o número do PR entre tentativas
    coder: dict[str, str] = {}  # id NATIVO da sessão do coder, p/ RESUMIR na correção (= contexto)

    async def _engine_turn(prompt: str, resume: str | None, model: str | None = None) -> None:
        # um turno do motor: edita o repo, alimenta o feed ao vivo (Fatia 2) e mede o token (D10/L).
        # `model` override = degrau de escalonamento (#242): força o modelo forte se o base travar.
        modelo_efetivo = model or modelo_do_motor
        config_hash = session_config_hash(model=modelo_efetivo)
        # guard de sessão (#266): só retoma se a config bate com a que criou a sessão nativa. O
        # escalonamento (#242) troca o modelo na correção → NÃO retomar sob modelo diferente (o
        # contexto/cache da sessão do modelo base não vale pro forte).
        if resume and not may_resume(coder.get("hash"), config_hash):
            resume = None
            if store is not None and now is not None:
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text="♻️ sessão não retomada: a config do motor mudou (ex.: modelo "
                         "escalonado) — começo sessão nova p/ não herdar contexto incompatível.",
                    author="system",
                )
        spec = RunSpec(
            tenant=run.tenant, repo=run.repo, workdir=workdir,
            prompt=prompt, model=modelo_efetivo, resume_session_id=resume,
        )
        started = await engine.start(spec)
        native = getattr(engine, "session_id", "") or (
            started.value if isinstance(started, Ok) else ""
        )
        if native:
            coder["native"] = native  # fixa p/ a próxima correção resumir o MESMO contexto
            coder["hash"] = config_hash  # e a config dela, p/ o guard de resume (#266)
        # cria a sessão ANTES do loop: se o motor TRAVAR (stall/idle-timeout) no meio, o `async for`
        # estoura e mesmo assim o `finally` grava o id nativo — p/ "responder depois do timeout"
        # retomar a MESMA sessão com contexto (start_session resume o native_session_id), não do 0.
        session = None
        if store is not None and now is not None:
            session = await store.create_session(
                run.tenant, run.id, engine.engine, now, config_hash=config_hash
            )
        tin = tout = 0
        try:
            async for event in guarded_events(engine.events()):  # deixa o motor editar o repo
                if store is not None and now is not None:
                    if event.kind is EngineEventKind.MESSAGE and event.text:
                        await store.append_session_event(
                            run.tenant, run.id, "message", now, text=event.text
                        )
                    elif event.kind is EngineEventKind.TOOL_CALL:
                        await store.append_session_event(
                            run.tenant, run.id, "tool_call", now, tool=event.tool
                        )
                if event.kind is EngineEventKind.FINISHED:
                    tin, tout = event.tokens_in, event.tokens_out
        finally:
            # o id nativo só é conhecido DURANTE o events() (chega no 1º AssistantMessage); re-lê e
            # grava — inclusive se o loop estourou por stall — p/ o resume humano achar a sessão.
            nid = getattr(engine, "session_id", "") or native
            if nid:
                coder["native"] = nid
                coder["hash"] = config_hash
                if session is not None and store is not None and now is not None:
                    await store.set_native_session(session.id, nid, now)
            # registra o custo SEMPRE — inclusive se o events() estourou por stall (sem FINISHED
            # → tin/tout=0 → cai no acumulado EXPOSTO pelo motor). Antes só gravava no sucesso:
            # a falha torrava token SEM aparecer no llm_call, o budget-guard nunca via o gasto, e o
            # driver re-despachava cego (os 15 runs do #289). Modelo REAL (não mais hardcoded).
            if not (tin or tout):
                tin = getattr(engine, "tokens_in", 0) or 0
                tout = getattr(engine, "tokens_out", 0) or 0
            if (tin or tout) and store is not None and now is not None:
                await store.record_llm_call(
                    tenant=run.tenant, run_id=run.id, provider="openrouter",
                    model=modelo_efetivo or "openrouter", tier="frontier",
                    tokens_in=tin, tokens_out=tout,
                    cost_usd=(tin + tout) / 1_000_000 * _COST_PER_MTOK, now=now,
                )

    async def implement(feedback: list[str]) -> PullRequest:
        prompt = base_prompt
        baseline_red = ""
        if feedback:
            prompt += "\nCorrija os pontos do review:\n- " + "\n- ".join(feedback)
        else:
            # isolamento por run (#225): limpa o /work p/ a base ANTES do motor — senão herda a
            # árvore do run anterior no /work compartilhado (PR contaminado, ex.: #250). Só na 1ª
            # tentativa: correções (feedback) editam SOBRE o trabalho já feito, não resetam.
            await git.reset_to_base(base)
            # guard de baseline (#247): o repo-alvo pode ter o pre-commit VERMELHO por DÍVIDA
            # pré-existente (ex.: 555 chaves i18n faltando repo-wide) → barra QUALQUER commit, não é
            # a mudança do fleet. Prova na base limpa p/ não culpar o modelo. Best-effort.
            try:
                baseline_red = await git.precommit_baseline()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — probe best-effort, nunca derruba o ciclo
                baseline_red = ""
            if baseline_red and store is not None and now is not None:
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text="⚠️ pre-commit do repo-alvo JÁ está vermelho na BASE (dívida "
                         "pré-existente) — vai barrar qualquer commit; não é a sua mudança.",
                )
        # correção RESUMINDO a sessão do coder: 1ª tentativa é sessão nova; correções resumem.
        # rascunho (sem feedback) no base; correção (feedback) no modelo_fin (forte se FINALIZE).
        await _engine_turn(
            prompt, coder.get("native") if feedback else None,
            model=modelo_fin if feedback else None,
        )
        await git.prepare_branch(branch)
        # diagnostics HARNESS-DRIVEN (#226): o motor subusa o code-intel p/ entender erro de build
        # (medido #46: tsc no braço). O harness roda validate_build e injeta os erros ESTRUTURADOS
        # p/ o motor corrigir com precisão. Gated + BEST-EFFORT (nunca derruba o ciclo) + bounded.
        if os.environ.get("ROBOTO_CODE_INTEL", "1") not in ("0", "false", "no"):
            try:
                # árvore de trabalho (não o diff commitado, vazio pré-commit — bug #226)
                changed = await git.working_changes()  # type: ignore[attr-defined]
                amostra = next((f for f in changed if f.endswith(_DIAG_EXTS)), "")
                diag = await asyncio.to_thread(code_intel_diagnostics, workdir, amostra)
                dtries = 0
                while diag and dtries < _DIAG_FIX_ATTEMPTS:
                    dtries += 1
                    if store is not None and now is not None:
                        await store.append_session_event(
                            run.tenant, run.id, "message", now,
                            text=f"↻ diagnostics (code-intel): corrigindo build (try {dtries}).",
                        )
                    await _engine_turn(
                        _diag_fix_prompt(diag), coder.get("native"), model=modelo_fin
                    )
                    diag = await asyncio.to_thread(code_intel_diagnostics, workdir, amostra)
            except Exception:  # noqa: BLE001 — diagnostics é best-effort; não derruba o ciclo
                pass
        # commit resiliente ao pre-commit hook (determinismo 1º, depois motor): prettier→autoformat,
        # i18n→stub, outro hook (doc-sync)→devolve a saída ao motor e re-tenta. Fonte ÚNICA com a
        # correção (resilient_commit) — era o buraco que matava motor bom (#57/#455).
        _msg = title if not feedback else f"{title} (correção)"
        await resilient_commit(
            git=git, workdir=workdir, message=_msg,
            hook_turn=lambda p, m: _engine_turn(p, coder.get("native"), model=m),
            modelo_base=modelo_do_motor, modelo_fin=modelo_fin, modelo_forte=modelo_forte,
            baseline_red=baseline_red, store=store, run=run, now=now,
        )
        # H: secret-scan com AUTO-CORREÇÃO — bloqueia o push e devolve ao motor p/ trocar o literal
        # por placeholder/env, re-escaneando. Esgotou → aborta (o push nunca sai com segredo).
        leak = await _guard_secrets(
            git, base, store=store, run=run, now=now, allowlist=secret_allowlist
        )
        fixes = 0
        while leak and fixes < _SECRET_FIX_ATTEMPTS:
            fixes += 1
            if store is not None and now is not None:
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text=f"↻ secret-scan: motor vai remover o literal (tentativa {fixes}).",
                )
            await _engine_turn(_secret_fix_prompt(leak), coder.get("native"), model=modelo_fin)
            await git.commit_all("remove literal com cara de segredo (secret-scan)")
            leak = await _guard_secrets(
                git, base, store=store, run=run, now=now, allowlist=secret_allowlist
            )
        if leak and not allow_secret:
            raise SecretLeakError(leak)  # persistiu após auto-correção → terminal (último recurso)
        if leak and allow_secret and store is not None and now is not None:
            # override humano (B): operador marcou falso-positivo — libera, mas AUDITA no feed
            await store.append_session_event(
                run.tenant, run.id, "message", now,
                text=f"⚠️ secret-scan OVERRIDE humano: push liberado apesar de — {leak}",
            )
        # #144/#455: diff vazio = o motor não editou nada. DISTINGUE dois casos pela ÚLTIMA mensagem
        # do motor: (a) no-op DELIBERADO (olhou e a issue JÁ estava resolvida — ex.: pnpm audit já
        # passa, deps já atualizadas) → SUCESSO sem PR (DONE), não "falha-fantasma"; (b) no-op
        # SILENCIOSO (o motor quebrou e não fez nada, sem concluir) → FALHA explícita (#144
        # preservado: não se revisa "o nada"). O sinal é determinístico (_deliberate_noop, sem LLM).
        diff_atual = await git.diff(base)
        if not diff_atual.strip():
            msgs: list[str] = []
            if store is not None:
                events = await store.session_events(run.id, 0, 500)
                msgs = [e.text for e in events if e.kind == "message" and e.text.strip()]
            if _deliberate_noop(msgs):
                if store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text="✅ Nada a mudar — issue já resolvida (sem diferença vs base); nenhum "
                             "PR aberto.",
                    )
                raise DeliberateNoopDone  # caller marca DONE sem PR (SUCESSO, não FAILED)
            raise RuntimeError("motor não editou nada (diff vazio vs base) — nada a revisar")
        # MÉTRICA DE REUSO (Ponytail): quantas chamadas do código novo reusam símbolos já no repo —
        # KPI de "reuse-first" por run. Best-effort; ROBOTO_REUSE_METRIC=0 desliga.
        if (
            store is not None and now is not None
            and os.environ.get("ROBOTO_REUSE_METRIC", "1") not in ("0", "false", "no")
        ):
            # FORA do event-loop: reuse_stat faz N `git grep` BLOQUEANTES (1 por símbolo). Num diff
            # grande (ex.: #290, 131 símbolos) isso CONGELAVA o loop → cockpit "offline" + watchdog
            # derrubava o run. asyncio.to_thread tira o bloqueio do loop (a métrica é só KPI).
            rs = await asyncio.to_thread(reuse_stat, diff_atual, workdir)
            if rs.total:
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text=f"♻️ reuso: {rs.reused}/{rs.total} chamadas do código novo reusam símbolos "
                    f"já existentes ({round(rs.ratio * 100)}%).",
                )
        # PORTA DE CI LOCAL (determinismo 1º): roda a MESMA porta do CI (lint/typecheck/test) ANTES
        # do push. Vermelho de CÓDIGO volta ao motor (bounded; última no forte) + re-commit;
        # verde → segue. Vermelho de INFRA (DB fora/deps) degrada p/ surfado (não trava, CI é juiz).
        # Fecha o buraco: o fleet não abre mais PR que o CI vai reprovar, e o vermelho fica VISÍVEL.
        if os.environ.get("ROBOTO_LOCAL_CI", "1") not in ("0", "off", "false", "no"):
            ci_cmds = discover_ci_commands(
                workdir, override=os.environ.get("ROBOTO_LOCAL_CI_CMDS", "")
            )
            # mudança SÓ-DOC não precisa de build/test (nem de subir serviços): poupa o turbo (CPU)
            # e o provisionamento. O CI do GitHub ainda roda tudo; aqui é só o gate local.
            if ci_cmds and only_docs_changed(changed_files_from_diff(diff_atual)):
                pulados = [n for n, _ in ci_cmds if n in ("test", "build")]
                ci_cmds = [(n, c) for n, c in ci_cmds if n not in ("test", "build")]
                if pulados and store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text=f"📄 mudança só-doc: pulo {'/'.join(pulados)} (sem subir serviços; o "
                        "CI do GitHub valida).",
                    )
            if ci_cmds:
                # RESILIÊNCIA: lê o CI do alvo (env/services/setup) p/ SUBIR o ambiente de teste e
                # rodar o `test` de verdade (não chutar "infra"). ROBOTO_PREPARE_ENV=0 desliga.
                tenv = (
                    read_target_env(workdir)
                    if os.environ.get("ROBOTO_PREPARE_ENV", "1") not in ("0", "off", "false", "no")
                    else TargetEnv()
                )

                def _run_ci() -> CiResult:  # closure: fixa setup/env/services do alvo nas re-rodas
                    return run_ci(
                        workdir, ci_cmds, setup=tenv.setup, env=tenv.env,
                        services=tenv.services, runner=ci_runner,
                    )

                # PROVISIONA os serviços do CI do alvo (postgres/redis…) EFÊMEROS, só se a task
                # roda teste. Sobem na REDE do fleet (localhost compartilhado) e CAEM no finally.
                # ROBOTO_PROVISION_SERVICES=0 desliga (usa o que já estiver no ambiente).
                _svcs = (
                    read_target_services(workdir)
                    if os.environ.get("ROBOTO_PROVISION_SERVICES", "1")
                    not in ("0", "off", "false", "no")
                    and any(n == "test" for n, _ in ci_cmds)
                    else []
                )
                _provisionado = False
                # GUARDA DE DISCO PRÉ-CI (#469, determinística): o disco da frota já encheu (92%) e
                # matou a CI com "No space left" MUDO ao subir o postgres. Antes de provisionar,
                # confere o disco: ≥ GC_PCT roda o GC do docker (poda build cache/dangling/efêmeros/
                # volumes órfãos, allowlist intocada); se após o GC ainda ≥ ABORT_PCT, NÃO sobe
                # serviço e SURFA o motivo no feed (⚠️) — melhor que o erro silencioso. Degrada OK
                # quando o disco não é legível (não bloqueia a CI por não saber). ROBOTO_DISK_*
                if _svcs:
                    _guarda = await asyncio.to_thread(
                        guard_disk_precheck,
                        _docker_cli,
                        gc_pct=float(os.environ.get("ROBOTO_DISK_GC_PCT", "85")),
                        abort_pct=float(os.environ.get("ROBOTO_DISK_ABORT_PCT", "92")),
                        cache_cap_gb=float(os.environ.get("ROBOTO_BUILD_CACHE_CAP_GB", "20")),
                    )
                    if not _guarda.ok:
                        if store is not None and now is not None:
                            await store.append_session_event(
                                run.tenant, run.id, "message", now, text=_guarda.reason,
                            )
                        _svcs = []  # sem espaço: não provisiona (teste roda sem efêmeros; CI juiz)
                if _svcs:
                    _nomes = await asyncio.to_thread(
                        provision, _svcs, run_id=run.id, self_container=socket.gethostname(),
                    )
                    _provisionado = bool(_nomes)
                    if _provisionado and store is not None and now is not None:
                        await store.append_session_event(
                            run.tenant, run.id, "message", now,
                            text=f"🧪 subi {len(_nomes)} serviço(s) efêmero(s) p/ o teste "
                            f"({', '.join(s.name for s in _svcs)}); derrubo no fim.",
                        )
                        # espera as portas ACEITAREM conexão (postgres só binda 5432 após iniciar) —
                        # melhor que sleep fixo; era por isso que o teste batia antes de pronto.
                        _pronto = await asyncio.to_thread(wait_ready, _svcs)
                        if not _pronto and store is not None and now is not None:
                            await store.append_session_event(
                                run.tenant, run.id, "message", now,
                                text="⏳ serviços efêmeros demoraram a aceitar conexão; "
                                "o setup/test ainda tenta.",
                            )
                    elif store is not None and now is not None:  # pediu serviço mas nada subiu
                        await store.append_session_event(
                            run.tenant, run.id, "message", now,
                            text="⚠️ não subi os serviços efêmeros (sem docker ou falha) — o teste "
                            "roda sem eles; o CI do GitHub é o gate obrigatório.",
                        )
                try:
                    ci = await asyncio.to_thread(_run_ci)
                    ci_tries = 0
                    while ci.fixable and ci_tries < _LOCAL_CI_FIX_ATTEMPTS:
                        ci_tries += 1
                        model_ci = (
                            modelo_forte
                            if (modelo_forte and ci_tries >= _LOCAL_CI_FIX_ATTEMPTS)
                            else modelo_fin
                        )
                        if store is not None and now is not None:
                            await store.append_session_event(
                                run.tenant, run.id, "message", now,
                                text=f"🔴 CI local `{ci.which}` reprovou → corrige ({ci_tries}).",
                            )
                        await _engine_turn(
                            _ci_fix_prompt(ci.which, ci.red), coder.get("native"), model=model_ci
                        )
                        await autoformat(workdir)
                        try:
                            await git.commit_all(f"{title} (fix CI {ci.which})")
                        except GitError:
                            pass  # hooks já passaram no 1º commit; re-commit é best-effort
                        ci = await asyncio.to_thread(_run_ci)
                    if ci.infra:
                        if store is not None and now is not None:
                            # HONESTA: diz se TENTAMOS subir o ambiente e qual serviço faltou,
                            # em vez do antigo "infra, não a sua mudança" cego.
                            if ci.prepared:
                                svc = (
                                    f" (faltou subir: {', '.join(ci.services)})"
                                    if ci.services else ""
                                )
                                detalhe = (
                                    f"tentei subir o ambiente (setup do repo) e `{ci.which}` "
                                    f"seguiu indisponível por infra{svc}"
                                )
                            else:
                                detalhe = (
                                    f"`{ci.which}` indisponível localmente e sem setup no repo p/ "
                                    "subir o ambiente de teste"
                                )
                            await store.append_session_event(
                                run.tenant, run.id, "message", now,
                                text=f"⚠️ CI local: {detalhe} — o CI do GitHub é OBRIGATÓRIO antes "
                                     "do merge.",
                            )
                    elif not ci.passed:
                        # ESCADA worker→gerente→humano (fatia 1, épico #322): o worker esgotou as
                        # tentativas; ANTES do humano, um GERENTE (motor FORTE, agêntico) pega o
                        # estado travado e tenta. Re-verifica o gate; só escala pro humano se ele
                        # também falhar. Determinístico: o harness decide QUANDO; o gerente resolve.
                        if make_manager is not None and ci.fixable:
                            if store is not None and now is not None:
                                await store.append_session_event(
                                    run.tenant, run.id, "message", now,
                                    text=f"🧑‍💼 worker empacou no `{ci.which}` — gerente (forte) "
                                         "assumindo…",
                                )
                            await run_manager(
                                make_manager, tenant=run.tenant, repo=run.repo, workdir=workdir,
                                prompt=manager_prompt(ci.which, ci.red, pr_title, contexto),
                                store=store, execution_id=run.id, now=now,
                            )
                            await autoformat(workdir)
                            try:
                                await git.commit_all(f"{title} (gerente)")
                            except GitError:
                                pass
                            ci = await asyncio.to_thread(_run_ci)  # re-verifica após o gerente
                            if ci.passed and store is not None and now is not None:
                                await store.append_session_event(
                                    run.tenant, run.id, "message", now,
                                    text=f"✅ gerente resolveu o `{ci.which}` — CI local verde, "
                                         "sem humano (escada worker→gerente).",
                                )
                        if not ci.passed:  # worker E gerente falharam → agora sim, humano
                            if store is not None and now is not None:
                                await store.append_session_event(
                                    run.tenant, run.id, "message", now,
                                    text=f"🚩 CI local `{ci.which}` segue vermelho (worker + "
                                         "gerente) — humano (PR não sai).",
                                )
                                if run.origin_chat_id:
                                    await store.enqueue_effect(
                                        run.tenant, run.id, "telegram_notify",
                                        {"chat_id": run.origin_chat_id,
                                         "text": f"🚩 #{run.issue_id}: CI local ({ci.which}) "
                                                 "vermelho após worker + gerente — precisa de "
                                                 "humano."},
                                        f"localci:{run.id}", now,
                                    )
                            raise RuntimeError(
                                f"CI local ({ci.which}) segue vermelho após worker + gerente — "
                                "escala p/ humano (não abre PR vermelho)"
                            )
                    elif ci.prepared and store is not None and now is not None:
                        # resiliência: subimos o ambiente e o teste passou DE VERDADE (não pulado)
                        await store.append_session_event(
                            run.tenant, run.id, "message", now,
                            text="🔧 subi o ambiente (setup do repo) e o `test` passou ✅ — "
                                 "validado de verdade, não pulado.",
                        )
                    elif ci_tries and store is not None and now is not None:
                        await store.append_session_event(
                            run.tenant, run.id, "message", now,
                            text=f"✅ CI local verde após {ci_tries} correção(ões) — PR verde.",
                        )
                finally:
                    if _provisionado:
                        _n = await asyncio.to_thread(teardown, run.id)
                        if _n and store is not None and now is not None:
                            await store.append_session_event(
                                run.tenant, run.id, "message", now,
                                text=f"🧹 derrubei {_n} serviço(s) efêmero(s) do teste.",
                            )
        # GATE DOC-IN-SYNC (determinismo 1º, #485): o repo-alvo IMPÕE doc (doc-guard/doc-sync) e o
        # motor mexeu em código SEM tocar doc → o PR nasce VERMELHO no doc-guard. O hint do prompt
        # não basta (modelo fraco ignora) — ESPELHA o gate do repo localmente e volta ao motor p/
        # ADICIONAR a doc antes do push ("fleet = superset do repo": segue a regra do alvo, não só
        # anuncia). NÃO faz skip silencioso (respeita "doc sempre"): se o motor não adicionar,
        # surfa e deixa o doc-guard do GitHub reprovar (humano decide). ROBOTO_DOC_GATE=0 desliga.
        if (
            doc_policy.enforced
            and os.environ.get("ROBOTO_DOC_GATE", "1") not in ("0", "off", "false", "no")
            and doc_in_sync_missing(changed_files_from_diff(await git.diff(base)), title)
        ):
            for _doc_try in range(_DOC_GATE_ATTEMPTS):
                if store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text=f"📄 doc-in-sync: mexi em código sem doc e o repo EXIGE — "
                        f"adicionando a doc ({_doc_try + 1}/{_DOC_GATE_ATTEMPTS}).",
                    )
                await _engine_turn(
                    _doc_gate_prompt(doc_policy.hint), coder.get("native"), model=modelo_fin
                )
                await autoformat(workdir)
                try:
                    await git.commit_all(f"{title} (doc-in-sync, #485)")
                except GitError:
                    pass
                if not doc_in_sync_missing(changed_files_from_diff(await git.diff(base)), title):
                    break
            else:
                if store is not None and now is not None:
                    await store.append_session_event(
                        run.tenant, run.id, "message", now,
                        text="⚠️ doc-in-sync: não consegui adicionar doc automaticamente — o PR vai "
                        "reprovar no doc-guard do repo; precisa de doc (ou `[skip-docs]`) humano.",
                    )
        # #281: o PUSH tem de incluir TUDO que o CI local validou (o worktree). Motor deixou arquivo
        # fora do commit (ex.: import órfão do #310) → CI local verde, GitHub vermelho.
        # commit_all faz `git add -A` e é no-op se a árvore está limpa.
        try:
            await git.commit_all(f"{title} (worktree validado localmente, #281)")
        except GitError:
            pass  # hook já passou antes; re-commit defensivo é best-effort
        await git.strip_coauthors(base)  # garante 'sem co-autor' (independe do hook do alvo)
        await git.push(branch)
        if "pr" not in state:
            # idempotência contra PR vivo: reaproveita o PR aberto do branch, se houver
            existing = await github.find_open_pr(run.repo, branch)
            if isinstance(existing, Ok) and existing.value is not None:
                state["pr"] = existing.value.number
            else:
                # P0b: PR NASCE DRAFT (não-mergeável). Só vira ready-for-review quando o review
                # APROVA (process_pr_run_tick). Um run escalado/não-aprovado nunca deixa um PR que o
                # humano mergeia num clique sem ver o 🚩 (furo do run-1047/#399).
                opened = await github.open_pr(
                    run.repo, title=title, body=await build_pr_body(), head=branch, base=base,
                    draft=True,
                )
                # #144: open_pr falho NÃO vira PR nº 0 silencioso — propaga e FALHA o run (senão o
                # review rodava sobre diff vazio). A msg do adapter traz o motivo real (422).
                if isinstance(opened, Err):
                    # #455 (GAP 2): o 422 "A pull request already exists"/"Validation Failed" NÃO é
                    # falha — o motor já abriu o PR via `gh` no chat. Em vez de matar o run, acha o
                    # PR aberto do branch (find_open_pr) e VINCULA-O ao run, seguindo o ciclo normal
                    # (review/CI). Só vira falha se NÃO achar PR aberto (preserva #144).
                    msg_err = str(opened.error.message)
                    _ja_existe = (
                        "422" in msg_err
                        or "already exists" in msg_err.lower()
                        or "validation failed" in msg_err.lower()
                    )
                    achado = (
                        await github.find_open_pr(run.repo, branch) if _ja_existe else opened
                    )
                    if (
                        _ja_existe and isinstance(achado, Ok) and achado.value is not None
                    ):
                        state["pr"] = achado.value.number
                        if store is not None and now is not None:
                            await store.append_session_event(
                                run.tenant, run.id, "message", now,
                                text=f"🔗 PR #{achado.value.number} já existia (aberto na "
                                     "sessão) — vinculado ao run, seguindo o ciclo.",
                            )
                    else:
                        raise RuntimeError(f"open_pr falhou: {opened.error}")
                else:
                    state["pr"] = opened.value.id.number
        number = state["pr"]
        diff = await github.get_pr_diff(PrId.github(run.repo, number))
        diff_text = diff.value if isinstance(diff, Ok) else ""
        if store is not None and now is not None and number:  # cache p/ o cockpit (Fatia 4)
            url = pr_url(forge, run.repo, number, host=forge_host)
            await store.set_execution_pr(run.id, number, url, diff_text, now)
        return PullRequest(number=number, author=str(engine.engine), title=title, diff=diff_text)

    review_gw: ModelGateway = gateway
    if store is not None and now is not None:  # mede também o review (JUDGE) no llm_call
        from roboto.app.metering import MeteredGateway

        review_gw = MeteredGateway(gateway, store, tenant=run.tenant, run_id=run.id, now=now)

    async def review(pr: PullRequest) -> ReviewVerdict:
        # ideia 1: injeta os achados do verify (code-intel) no review como "possíveis" (avaliar),
        # pra o revisor não aprovar por cima. Reusa o cache do _run_verify (do build_pr_body).
        vr = verify_cache.get("last")
        # só alimenta o review quando o verify é confiável E achou algo (senão None = normal).
        achados = (
            vr.introduzidos if (vr is not None and vr.disponivel and vr.introduzidos) else None
        )
        # review ESTRUTURADO (Trilha D): findings tipados → inline enxuto (<details> p/ evidência).
        strategy = os.environ.get("ROBOTO_REVIEW_STRATEGY", "single")
        # P0.1: o review recebe o AGENTS.md do repo-alvo — antes julgava "aderência ao AGENTS.md"
        # sem receber o arquivo (a dimensão `conformidade` operava no vácuo).
        res = await revisar_pr(
            pr, review_gw, reviewer=reviewer, verify_findings=achados, strategy=strategy,
            convencoes=read_agents_conventions(workdir),
        )
        findings = res.value if isinstance(res, Ok) else []
        # P1c: o review NÃO aprova sobre CI vermelha — se os checks do PR estão vermelhos, injeta um
        # bloqueador determinístico (run-1047 chegou a "aprovado ✅" com o `test` sem rodar).
        ci_now = await github.check_failures(PrId.github(run.repo, pr.number))
        if isinstance(ci_now, Ok) and (bloq_ci := ci_blocker_finding(ci_now.value)) is not None:
            findings = [bloq_ci, *findings]
        # GATE DE CONFLITO: PR dirty (conflita com a base) → bloqueador (o diff não reflete o merge)
        ms_now = await github.pr_mergeable_state(PrId.github(run.repo, pr.number))
        bloq_cf = conflict_blocker_finding(ms_now.value) if isinstance(ms_now, Ok) else None
        if bloq_cf is not None:
            findings = [bloq_cf, *findings]
        inline, body, aprovado = montar_review(findings)
        pr_id = PrId.github(run.repo, pr.number)
        if isinstance(await github.submit_review(pr_id, body, inline), Err):
            await github.comment_pr(pr_id, body)  # linhas fora do diff → só o resumo
        # feedback RICO p/ a correção: severidade + título + local + recomendação de cada finding
        issues = [
            f"[{f.severidade}] {f.titulo} ({f.arquivo}:{f.linha}) — {f.recomendacao}"
            for f in findings
        ]
        # GATE DE VERIFICABILIDADE (rede de segurança): humano → needs-human, não barra verificável
        aprovado, issues = await route_human_blockers(
            findings, issues, aprovado,
            github=github, store=store, run=run, pr_number=pr.number, now=now,
        )
        # #3 visibilidade: surfa o VEREDITO do review no feed a cada tentativa. Sem isto o console
        # só mostrava o lado do implement (CI local) — o operador não via O QUÊ o review reprovou
        # entre as voltas, só o agregado final no encerramento. Agora cada review deixa rastro.
        if store is not None and now is not None:
            if aprovado:
                texto_review = "🔍 Review: aprovado ✅ — sem bloqueadores."
            else:
                detalhe = "\n".join(f"• {problema}" for problema in issues) or "• (sem detalhe)"
                texto_review = f"🔍 Review: reprovou 🔴 ({len(issues)} ponto(s)):\n{detalhe}"
            await store.append_session_event(
                run.tenant, run.id, "message", now, text=texto_review,
            )
        # second brain (Fatia 1): registra o FATO do review (veredito + títulos dos findings) —
        # greppável; alimenta o refino/impl de relacionadas. Dedup por ref (review vigente).
        if store is not None and now is not None:
            titulos = "; ".join(f.titulo for f in findings[:5]) or "sem apontamentos"
            veredito = "aprovado" if aprovado else "reprovado"
            await store.remember(
                run.tenant,
                f"Review PR #{pr.number} (issue #{run.issue_id}): {veredito}. {titulos}"[:400],
                kind="fato", ref=f"#{run.issue_id}", now=now, unique_by_ref=True,
            )
        # fecha MENORES (toggle ROBOTO_CLOSE_MINORS): review aprovou (0 bloqueador) mas sobraram
        # ressalvas MENORES → UMA passada de polimento BOUNDED, SÓ se há orçamento de tentativa
        # (senão aceita). Menor NUNCA bloqueia/falha o run; os findings vão injetados na correção.
        menores = [
            f"[{f.severidade}] {f.titulo} ({f.arquivo}:{f.linha}) — {f.recomendacao}"
            for f in findings
            if f.severidade == "menor"
        ]
        state["review_calls"] = state.get("review_calls", 0) + 1
        close_minors = os.environ.get("ROBOTO_CLOSE_MINORS", "0") in ("1", "true", "yes")
        if _should_polish_minors(
            aprovado=aprovado, close_minors=close_minors, n_minores=len(menores),
            minor_done=bool(state.get("minor_done")), review_calls=state["review_calls"],
            max_attempts=max_attempts,
        ):
            state["minor_done"] = 1  # uma passada só (conservador); depois aceita o que sobrar
            if store is not None and now is not None:
                await store.append_session_event(
                    run.tenant, run.id, "message", now,
                    text=f"🧹 Fechando {len(menores)} menor(es) não-bloqueante(s) — passada de "
                    "polimento (depois aceita o que sobrar; menor não bloqueia).",
                )
            return ReviewVerdict(approved=False, issues=menores, summary=body[:200])
        # AUTO-MERGE RESILIENTE (#370, toggle ROBOTO_AUTO_MERGE, default OFF — inverte o D7 só
        # quando ligado): a review aprovou → MARCA o PR como `approved` no pr_state; o laço
        # `process_automerge_tick` mergeia quando ficar `mergeable=CLEAN` e RE-TENTA. O merge inline
        # antigo corria com a CI (405 → "mergeie manual" → encalhe mudo, #515) — morto aqui.
        if (
            aprovado and os.environ.get("ROBOTO_AUTO_MERGE", "0") in ("1", "true", "yes")
            and store is not None and now is not None
        ):
            # só vira approved + zera merge_tries (tentativa fresca, #382 B2). NÃO mexe nos shas:
            # get_pr_head é o NOME DA BRANCH, não o sha (#381) — quem mantém os shas é o poll.
            prev = await store.get_pr_state(run.tenant, run.repo, pr.number)
            base = prev or PrState(last_seen_sha="", last_activity_at=now, reviewed_sha="")
            await store.set_pr_state(
                run.tenant, run.repo, pr.number,
                dataclasses.replace(base, approved=True, merge_tries=0),
            )
            await store.append_session_event(
                run.tenant, run.id, "message", now,
                text="🤖 review aprovou → auto-merge quando o PR ficar CLEAN (CI verde). "
                "Não mergeia mais cru no review — o laço re-tenta até concluir (fim do encalhe).",
            )
        return ReviewVerdict(approved=aprovado, issues=issues, summary=body[:200])

    return await correction_cycle(implement=implement, review=review, max_attempts=max_attempts)


async def manager_rescue_to_pr(
    make_manager: MakeManager,
    *,
    github: Forge,
    git: GitOps,
    store: Store,
    run: Run,
    workdir: str,
    base: str,
    failure: str,
    now: datetime,
) -> bool:
    """Escada worker→gerente→humano na FALHA DE IMPLEMENTAÇÃO (não só CI-vermelho, #322).

    O worker travou/falhou ANTES de abrir um PR. O GERENTE (motor forte, agêntico) ASSUME a task no
    workdir; se produzir mudança, o harness commita, empurra e abre/reaproveita o PR (fica p/ o
    merge humano). Sem mudança → escala pro humano (não abre PR vazio). ONE-SHOT: o chamador roda
    isto no tick da falha e NÃO re-enfileira — se o gerente também não resolve, vira FAILED.
    Determinismo-primeiro: o harness decide QUANDO (worker esgotou) e commita/abre o PR; o gerente
    só IMPLEMENTA. True se abriu/reaproveitou PR (run → VERIFYING), False se não (→ FAILED)."""
    branch = f"roboto/run-{run.id}"
    issue_title, issue_body = run.issue_id, ""
    if run.issue_id.isdigit():
        got = await github.get_issue(IssueId.github(run.repo, int(run.issue_id)))
        if isinstance(got, Ok):
            issue_title, issue_body = got.value.title, got.value.body
    await store.append_session_event(
        run.tenant, run.id, "message", now,
        text="🧑‍💼 worker falhou antes do PR — gerente (forte) assumindo a implementação…",
    )
    await run_manager(
        make_manager, tenant=run.tenant, repo=run.repo, workdir=workdir,
        prompt=manager_takeover_prompt(issue_title, issue_body, failure),
        store=store, execution_id=run.id, now=now,
    )
    await autoformat(workdir)
    try:
        await git.commit_all(f"{issue_title} (gerente)")
    except GitError:
        pass
    changed = await git.changed_files(base)  # type: ignore[attr-defined]
    if not changed:  # gerente não produziu mudança → humano (não abre PR vazio)
        await store.append_session_event(
            run.tenant, run.id, "message", now,
            text="🚩 gerente também não produziu mudança — precisa de humano (PR não sai).",
        )
        return False
    await git.strip_coauthors(base)  # garante 'sem co-autor' no PR do gerente também
    await git.push(branch)
    existing = await github.find_open_pr(run.repo, branch)
    if isinstance(existing, Ok) and existing.value is not None:
        number = existing.value.number
    else:
        _files = "\n".join(f"- `{f}`" for f in changed[:30])
        _mais = f"\n…e mais {len(changed) - 30} arquivo(s)." if len(changed) > 30 else ""
        body = (
            f"Fecha #{run.issue_id}.\n\n"
            "Implementado pela escada **worker→gerente**: o worker não concluiu antes do PR; o "
            "gerente (motor forte) assumiu e levou a task ao fim pela spec da issue.\n\n"
            f"### Arquivos alterados ({len(changed)})\n{_files}{_mais}\n\n"
            "> Resumo completo das mudanças na mensagem do commit. Review + merge humanos."
        )
        opened = await github.open_pr(
            run.repo, title=issue_title, body=body, head=branch, base=base
        )
        if isinstance(opened, Err):
            await store.append_session_event(
                run.tenant, run.id, "message", now,
                text=f"🚩 gerente implementou mas o open_pr falhou: {opened.error} — humano.",
            )
            return False
        number = opened.value.id.number
    await store.append_session_event(
        run.tenant, run.id, "message", now,
        text=f"✅ gerente assumiu, implementou e abriu o PR #{number} (escada worker→gerente) — "
             "falta o merge humano.",
    )
    if run.origin_chat_id:
        await store.enqueue_effect(
            run.tenant, run.id, "telegram_notify",
            {"chat_id": run.origin_chat_id,
             "text": f"✅ #{run.issue_id}: o gerente assumiu e abriu o PR #{number}. "
                     "Falta o merge humano."},
            f"mgr-rescue:{run.id}", now,
        )
    return True


async def process_pr_run_tick(
    engine: CodingEngine,
    gateway: ModelGateway,
    github: Forge,
    store: Store,
    *,
    tenant: str,
    workdir_root: str,
    reviewer: str,
    git_factory: Callable[[str], GitOps],
    now: Callable[[], datetime],
    base: str = "main",
    repo_bases: Mapping[str, str] | None = None,  # base POR-REPO (#331); run.repo ausente → `base`
    repo_models: Mapping[str, str] | None = None,  # modelo do motor POR-REPO (#331 p2)
    repo_personas: Mapping[str, str] | None = None,  # persona do impl POR-REPO (#331 p2)
    lease_seconds: int = 3600,  # ciclo é longo; lease generoso p/ o sweeper não reclamar no meio
    wip_limit: int = 0,  # backpressure (J): cap de runs ativos por tenant; 0 = sem limite
    self_assign_login: str = "",  # #150: login do fleet p/ self-assign; "" = não atribui
    persona: str = "",  # âncora de papel opcional (A/B atrás de flag) — ver roboto/persona.py
    decider: Decider | None = None,  # Jev degrau-2 do tier (#242); None = só determinístico
    hub: SessionHub | None = None,  # gate por ação (#271): sessão viva p/ o callback aguardar
    approval_policy: Policy | None = None,  # policy de 2 eixos; None = sem gate (fluxo autônomo)
    make_manager: MakeManager | None = None,  # escada worker→gerente→humano (fatia 1, #322)
    github_token: str = "",  # setado → run em git worktree ISOLADO (anti-contenção); "" = legado
    ensure_token_fresh: Callable[[], Awaitable[None]] | None = None,  # pré-spawn (anti-401-mid-run)
    forge: str = "github",  # URL de display por forge (Q6); default = github (byte-idêntico)
    forge_host: str = "",  # host self-hosted/Enterprise da URL de display (Q6); "" = default
    secret_allowlist: Allowlist | None = None,  # allowlist humana do secret-scan (H, #455)
) -> None:
    """Pega o próximo run da fila e roda o ciclo. Aprovado -> VERIFYING; desistiu -> FAILED.

    Recuperável (não se perde): run keyed no banco; em restart, lease expira -> sweeper re-enfileira
    -> reprocessa (branch força-push, PR reaproveitado via find_open_pr). Merge = gate humano (D7).
    """
    moment = now()
    run = await store.claim_next_queued(
        tenant, moment, lease_seconds, agent="impl", wip_limit=wip_limit
    )
    if run is None:
        return
    # PRÉ-SPAWN: garante que a assinatura tem token com TTL p/ o run INTEIRO (anti-401-mid-run, O).
    # Só agora (run capturado) — não a cada tick de 5s. Best-effort: erro não derruba o ciclo.
    if ensure_token_fresh is not None:
        try:
            await ensure_token_fresh()
        except Exception:  # noqa: BLE001 — refresh é best-effort; segue com o token atual
            logging.getLogger(__name__).warning("pré-spawn token-sync falhou; sigo com o atual")
    # base POR-REPO (#331) + DISCOVERY: override explícito > default branch descoberta do repo-alvo
    # (fim do palpite cravado "main" que violava GitFlow de repo com default `develop`).
    base = await resolve_base(
        run.repo, repo_bases, base, lambda: SubprocessGit(f"/work/{run.repo}").default_branch()
    )
    persona = (repo_personas or {}).get(run.repo, persona)  # persona POR-REPO (#331 p2)
    repo_engine_model = (repo_models or {}).get(run.repo, "")  # modelo do motor POR-REPO (#331 p2)

    # #150: o fleet "levanta a mão" — self-assign da issue ao assumir (best-effort, não derruba).
    if self_assign_login and run.issue_id.isdigit():
        await github.add_assignee(
            IssueId.github(run.repo, int(run.issue_id)), self_assign_login
        )

    # gate de prontidão ANTES de implementar: issue esqueleto -> pede ao humano, NÃO chuta (D28)
    if run.issue_id.isdigit():
        issue = await github.get_issue(IssueId.github(run.repo, int(run.issue_id)))
        if isinstance(issue, Ok):
            title, body = issue.value.title, issue.value.body
            # SELF-HEAL (fatia 2, #322): dependências NOMEADAS (não-`#N`) que não viraram issue →
            # abre esqueleto rastreado + comenta no pai, destravando a cadeia (ex.: a #286 dependia
            # de "T1/T2" que o parser de `#N` não via). ROBOTO_SELF_HEAL_DEPS liga (impacta: cria
            # issue). Esqueleto nasce sem DoR → o próprio gate abaixo não deixa codar sem refino.
            if (
                os.environ.get("ROBOTO_SELF_HEAL_DEPS", "").lower() in ("1", "true", "yes", "on")
                and named_deps(body)
            ):
                _lst = await github.list_open_issues_full(run.repo, limit=60)
                _titles = [i.title for i in _lst.value] if isinstance(_lst, Ok) else []

                async def _create(repo: str, ttl: str, bdy: str) -> int | None:
                    r = await github.create_issue(repo, ttl, bdy)
                    return r.value.id.number if isinstance(r, Ok) else None

                async def _comment(repo: str, n: int, txt: str) -> None:
                    await github.comment(IssueId.github(repo, n), txt)

                async def _add_label(repo: str, n: int, label: str) -> None:
                    # sem setter de label cru: projeta o status:* canônico (fallback = add_label).
                    status = from_github_label(label)
                    if status is not None:
                        await github.set_status(IssueId.github(repo, n), status)
                    else:
                        await github.add_label(IssueId.github(repo, n), label)

                async def _update_body(repo: str, n: int, new_body: str) -> None:
                    cur = await github.get_issue(IssueId.github(repo, n))  # relê o título
                    if isinstance(cur, Ok):
                        await github.update_issue(
                            IssueId.github(repo, n), title=cur.value.title, body=new_body
                        )

                _criados = await heal_missing_deps(
                    repo=run.repo, parent=int(run.issue_id), body=body, existing_titles=_titles,
                    create_issue=_create, comment=_comment,
                    add_label=_add_label, update_body=_update_body,
                )
                if _criados:
                    await store.append_session_event(
                        run.tenant, run.id, "message", moment,
                        text=f"⚙️ self-heal: abri {len(_criados)} dependência(s) faltante(s) "
                             f"({', '.join(f'#{n}' for n in _criados)}) — gravei a aresta "
                             "`Depende de #N` no corpo e re-bloqueei (status:blocked) até refino.",
                    )
            # gate de PRONTIDÃO por LABEL (#1046): `status:blocked` é o veredito humano/refino de
            # que a issue NÃO está pronta — captura bloqueio que o parser de `#N` não vê (ex.: a
            # #286 dependia de T1/T2 que nem eram issue). Não coda; espera destravar (label sai).
            labs = await github.get_issue_labels(IssueId.github(run.repo, int(run.issue_id)))
            if isinstance(labs, Ok) and (bl := blocking_labels(labs.value)):
                await github.comment(
                    IssueId.github(run.repo, int(run.issue_id)),
                    f"Issue marcada não-pronta ({', '.join(bl)}) — não implemento até destravar.",
                )
                await store.set_state(run.id, RunState.WAITING, moment)
                return
            # gate de DEPENDÊNCIA (J): "blocked by #N" e a #N ainda ABERTA → não coda, espera.
            # Serializa o que colide (ex.: #220 depende do #79) e evita codar sobre o inexistente.
            for bloq in blocked_by(f"{title}\n{body}"):
                st = await github.get_issue_state(IssueId.github(run.repo, bloq))
                if not (isinstance(st, Ok) and st.value == "open"):
                    continue  # fechada → resolvida
                # aberta MAS `status:done` = feita (no-op "já revalidado"), o GitHub só não fechou →
                # RESOLVIDA, não bloqueia. Senão o dependente fica WAITING pra sempre e o driver
                # re-despacha em loop (bug do #663←#659-662, todas status:done+open). (#455)
                labs = await github.get_issue_labels(IssueId.github(run.repo, bloq))
                if isinstance(labs, Ok) and is_done_issue(labs.value):
                    continue
                await github.comment(
                    IssueId.github(run.repo, int(run.issue_id)),
                    f"Bloqueada por #{bloq} (ainda aberta) — não implemento até ela fechar.",
                )
                await store.set_state(run.id, RunState.WAITING, moment)
                return
            # gate anti-codar-definição (#158): task de DEFINIÇÃO não vira código — seu "done" é a
            # spec aprovada. Só bloqueia quando a classificação é CONFIANTE (keyword); "sem critério
            # + sem keyword" é ambíguo (dev incompleto) → deixa o gate de DoR pedir pra completar.
            tclass = classificar_task(title, body)
            if tclass.task_type is TaskType.DEFINICAO and tclass.confianca == "alta":
                await github.comment(
                    IssueId.github(run.repo, int(run.issue_id)),
                    "Esta é uma task de **definição** (produz spec/decisão, não código) — não vou "
                    f"implementar. Sinais: {', '.join(tclass.sinais)}. 'Done' = spec aprovada.",
                )
                await store.set_state(run.id, RunState.WAITING, moment)
                return
            # right-sizing NÃO bloqueia o impl (revertido): contar critério é proxy ruim de
            # épico — uma feature coesa pode ter 9 critérios (#297). O sinal é advisory no REFINO
            # (loops, via `assess_epic` + Jev); aqui o impl confia que o refino já right-sizou.
            verdict = check_issue_readiness(IssueDraft(title=title, body=body))
            if not verdict.ready:
                falta = ", ".join(verdict.missing)
                msg = f"Issue incompleta para dev — falta: {falta}. Complete e eu sigo."
                await github.comment(IssueId.github(run.repo, int(run.issue_id)), msg)
                if run.origin_chat_id:  # eco no Telegram de quem pediu (D30)
                    await store.enqueue_effect(
                        run.tenant, run.id, "telegram_notify",
                        {"chat_id": run.origin_chat_id,
                         "text": f"⚡ #{run.issue_id}: falta {falta}. Complete a issue e eu sigo."},
                        f"dor-wait:{run.id}", moment,
                    )
                await store.set_state(run.id, RunState.WAITING, moment)
                return

    # ISOLAMENTO por-run (anti-contenção): com token, cada run roda num git worktree próprio —
    # runs de issues diferentes não se atropelam mais no clone único. Sem token = legado (clone
    # compartilhado + reset_to_base). Erro ao preparar o worktree → FAILED (não roda errado).
    _wt_isolated = bool(github_token)
    if _wt_isolated:
        _wt = await ensure_run_worktree(
            run.repo, run.id, base=base, token=github_token, workdir_root=workdir_root
        )
        if isinstance(_wt, Err):
            await store.set_state(run.id, RunState.FAILED, moment)
            await store.append_session_event(
                run.tenant, run.id, "message", moment,
                text=f"⚠️ não preparei o workspace isolado: {_wt.error.message}",
            )
            return
        workdir = _wt.value
    else:
        workdir = f"{workdir_root}/{run.repo}"
    # override humano do secret-scan (B): operador liberou este run (FP) → ciclo não aborta no scan
    secret_ok = await store.is_secret_allowed(run.id)
    # gate por ação (#271, opt-in): com hub+policy, cada ação do motor passa pelo gate humano
    # (policy → auto/ask/off). Default OFF → fluxo autônomo (bypassPermissions) intacto.
    set_approval = getattr(engine, "set_approval", None)
    gate_hub = hub if (approval_policy is not None and callable(set_approval)) else None
    if gate_hub is not None and approval_policy is not None and set_approval is not None:
        live = gate_hub.open(run.id)
        set_approval(
            make_policy_callback(
                store=store, live=live, tenant=tenant, execution_id=run.id,
                policy=approval_policy, now=now,
            )
        )
    try:
        result = await run_pr_cycle(
            engine=engine,
            gateway=gateway,
            github=github,
            git=git_factory(workdir),
            run=run,
            workdir=workdir,
            reviewer=reviewer,
            base=base,
            store=store,  # medição de token (llm_call)
            now=moment,
            allow_secret=secret_ok,
            secret_allowlist=secret_allowlist,  # allowlist humana do secret-scan (H, #455)
            persona=persona,
            engine_model=repo_engine_model,  # modelo do motor POR-REPO (#331 p2)
            decider=decider,
            make_manager=make_manager,
            forge=forge, forge_host=forge_host,  # URL de display por forge (Q6)
        )
    except DeliberateNoopDone:
        # #455 (GAP 1): o motor olhou e a issue JÁ estava resolvida (diff vazio DELIBERADO) →
        # SUCESSO sem PR. O feed ("✅ Nada a mudar…") já foi emitido no ciclo. Marca DONE e sai
        # (não é FAILED).
        await store.set_state(run.id, RunState.DONE, moment)
        return
    except Exception as exc:  # noqa: BLE001 — motor travado (watchdog) / git / PR: tira de RUNNING
        # OBSERVABILIDADE: alguns erros (ex.: engine/CLI) têm str() vazio → a msg virava "execução
        # falhou:" sem nada (inútil p/ diagnóstico). Agora caímos no TIPO do erro + logamos o
        # traceback no daemon (antes era engolido no append_session_event).
        detalhe = str(exc).strip() or type(exc).__name__
        _log.exception("process_pr_run_tick run #%s falhou: %s", run.id, detalhe)
        # Re-enfileira (auto-retry) OU vira FAILED terminal conforme a política (classificar_retry):
        # motor travado (idle-timeout) → 1x; transitório de provedor (402/429/5xx) → até o teto. O
        # daemon retoma SOZINHO (o humano não re-dispara). `str(TimeoutError())` é vazio, por isso a
        # política casa no TIPO do erro, não na mensagem (bug do #1042: stall virava retry mudo).
        nxt = run.attempt + 1
        re_enfileira, categoria = classificar_retry(exc, detalhe, run.attempt)
        if re_enfileira:
            await store.requeue_run_with_backoff(run.id, nxt, backoff_until(nxt, moment), moment)
            txt = (
                f"⏳ motor travado (stream mudo) — re-enfileirado 1x (tentativa {nxt}); se travar "
                f"de novo vira terminal. Retoma sozinho, sem ação sua."
                if categoria == "stall"
                else f"⏳ erro transitório (provedor) — re-enfileirado (tentativa {nxt}) com "
                f"backoff; retoma sozinho quando passar: {detalhe}"
            )
            await store.append_session_event(run.tenant, run.id, "message", moment, text=txt)
            return
        # ESCADA worker→gerente→humano na FALHA (não só CI-vermelho, #322): as re-tentativas
        # determinísticas esgotaram. ANTES de virar FAILED p/ o humano, o GERENTE (forte) ASSUME a
        # task e tenta levar até o PR. Gatilho SEGURO: pula transitório-de-provedor (gerente não
        # conserta cota), secret-leak (nunca empurrar após vazar) e o caso CI-vermelho que JÁ usou
        # o gerente (o `detalhe` menciona "gerente"). ONE-SHOT (não re-enfileira) → sem loop.
        _ja_usou_gerente = "gerente" in detalhe.lower()
        if (
            make_manager is not None and categoria != "provedor"
            and not isinstance(exc, SecretLeakError) and not _ja_usou_gerente
        ):
            try:
                rescued = await manager_rescue_to_pr(
                    make_manager, github=github, git=git_factory(workdir), store=store,
                    run=run, workdir=workdir, base=base, failure=detalhe, now=moment,
                )
            except Exception:  # noqa: BLE001 — resgate best-effort; falha → terminal p/ humano
                _log.exception("manager rescue run #%s falhou", run.id)
                rescued = False
            if rescued:
                await store.set_state(run.id, RunState.VERIFYING, moment)
                return
        await store.set_state(run.id, RunState.FAILED, moment)
        op = classify_provider_error(str(exc))  # billing/cota do provider → msg clara, não bug
        await store.append_session_event(
            run.tenant, run.id, "message", moment,
            text=op or f"⚠️ execução falhou: {detalhe}",
        )
        return
    finally:
        if gate_hub is not None and set_approval is not None:
            set_approval(None)  # limpa o gate do motor compartilhado após o run (#271)
            gate_hub.close(run.id)
        if _wt_isolated:  # remove o worktree do run (disco) — o PR já foi empurrado p/ o origin
            await remove_run_worktree(run.repo, run.id, workdir_root=workdir_root)
    await store.set_state(
        run.id, RunState.VERIFYING if result.approved else RunState.FAILED, moment
    )
    # P0b: o PR nasce DRAFT — aqui decidimos se vira mergeável. APROVADO → promove a ready (humano
    # mergeia). ESCALADO → fica draft + label `needs-human` (GitHub não deixa mergear PR draft).
    _pr = result.pr
    if _pr is not None and _pr.number:
        if result.approved:
            _r = await github.mark_pr_ready(PrId.github(run.repo, _pr.number))
            if isinstance(_r, Err):
                await store.append_session_event(
                    run.tenant, run.id, "message", moment,
                    text=f"⚠️ PR #{_pr.number} aprovado mas não consegui tirar do draft "
                         f"({_r.error}) — fica draft; marque 'Ready for review' no GitHub.",
                )
        else:
            await github.add_pr_label(PrId.github(run.repo, _pr.number), "needs-human")
    if not result.approved:
        # terminal VISÍVEL no console: sem isto, o feed termina na última msg do implement (ex.: o
        # aviso benigno de CI local INFRA) e o run vira `failed` SEM explicação — parece que o CI
        # local falhou. Surface o motivo real: o review não aprovou após N tentativas + pendências.
        pendencias = "; ".join(result.issues[:5]) if result.issues else "sem pendências registradas"
        await store.append_session_event(
            run.tenant, run.id, "message", moment,
            text=f"🚩 Encerrado sem aprovação após {result.attempts} tentativa(s) de review — "
                 f"precisa de humano. Pendências do review: {pendencias}",
        )
    if run.origin_chat_id:  # status final volta pro Telegram de quem pediu (D30)
        pr = result.pr
        ref = f" (PR #{pr.number})" if pr is not None else ""
        txt = (
            f"✅ #{run.issue_id}: implementei e o review aprovou{ref}. Falta o merge humano."
            if result.approved
            else f"⚠️ #{run.issue_id}: não aprovei após {result.attempts} tentativa(s){ref}."
        )
        await store.enqueue_effect(
            run.tenant, run.id, "telegram_notify",
            {"chat_id": run.origin_chat_id, "text": txt}, f"done:{run.id}", moment,
        )


# bound de auto-correção por PR (#233). VALIDADO pela literatura: o ganho da auto-correção se
# concentra nas ~2 primeiras rodadas (76–95%); além de ~4 cai a zero (falta de CONTEXTO, não de
# tentativas). "Três é o número mágico" (arXiv 2607.05197, 2604.10508). Alinha com max_attempts=3.
_CORRECT_MAX_ATTEMPTS = 3
# a partir desta rodada de correção (prior inclui a atual), o coder sobe pro modelo forte (#242
# Fatia 3): 1ª no base barato; não convergiu → forte, antes de bater o bound e escalar p/ humano.
_CORRECT_ESCALATE_AT = 2


def _correct_prompt(repo: str, pr_number: int, workdir: str, issues: list[str]) -> str:
    # P0.1: o correct também recebe as convenções do repo-alvo (antes só impl/refine recebiam) —
    # ao corrigir apontamentos, o motor relê a regra real do repo, não corrige no vácuo.
    conv = read_agents_conventions(workdir)
    conv_block = f"\n\n{conv}\n" if conv else ""
    return (
        f"Corrija os APONTAMENTOS do review no PR #{pr_number} do repo {repo} (cwd {workdir}). "
        "Você está NA branch do PR, com o código já implementado — faça SÓ os ajustes abaixo, sem "
        "reimplementar nem sair do escopo. Self-check rápido (lint/typecheck + teste SÓ do que "
        "mexeu, não a suíte); se o ambiente não deixar rodar (infra/DB), NÃO insista — conclua. "
        "NUNCA rode `git stash`, `git reset`, `git checkout -- ` nem `git clean` — DESCARTA o seu "
        "trabalho (exec #88 perdeu tudo num stash); o FLEET cuida do git. "
        f"{conv_block}"
        "Pontos do review:\n- " + "\n- ".join(issues)
    )


async def process_correct_tick(
    engine: CodingEngine,
    gateway: ModelGateway,
    github: Forge,
    store: Store,
    *,
    tenant: str,
    workdir_root: str,
    reviewer: str,
    git_factory: Callable[[str], GitOps],
    now: Callable[[], datetime],
    base: str = "main",
    repo_bases: Mapping[str, str] | None = None,  # base POR-REPO (#331)
    lease_seconds: int = 3600,
    secret_allowlist: Allowlist | None = None,  # allowlist humana do secret-scan (H, #455)
) -> None:
    """B — corrige um PR JÁ ABERTO conforme o review, no PRÓPRIO branch do PR. `run.issue_id`
    carrega o NÚMERO do PR. Fluxo: checkout da branch do PR (contexto do PR, não da base) → review
    independente (revisor≠autor) → se reprova, o motor corrige os apontamentos → commit → force-push
    (atualiza o MESMO PR) → re-review → comenta. Merge = gate humano (D7)."""
    moment = now()
    run = await store.claim_next_queued(tenant, moment, lease_seconds, agent="correct")
    if run is None:
        return
    base = await resolve_base(  # base POR-REPO (#331) + discovery da default branch do repo-alvo
        run.repo, repo_bases, base, lambda: SubprocessGit(f"/work/{run.repo}").default_branch()
    )
    if not run.issue_id.isdigit():
        await store.set_state(run.id, RunState.FAILED, moment)
        return
    pr_number = int(run.issue_id)
    pr_id = PrId.github(run.repo, pr_number)
    workdir = f"{workdir_root}/{run.repo}"
    git = git_factory(workdir)

    async def _review_now(previas: list[str] | None = None) -> ReviewVerdict:
        diff = await github.get_pr_diff(pr_id)
        pr = PullRequest(
            number=pr_number,
            author=str(engine.engine),
            title=f"PR #{pr_number}",
            diff=diff.value if isinstance(diff, Ok) else "",
        )
        # anchora o re-review nos pontos ANTERIORES (#151/convergência): o juiz VERIFICA se cada um
        # foi resolvido, em vez de re-revisar do zero e inventar bloqueadores novos a cada rodada
        # (era por que o loop review→correção→re-review nunca fechava — #254).
        res = await revisar_pr(pr, gateway, reviewer=reviewer, contexto_previo=previas)
        findings = res.value if isinstance(res, Ok) else []
        issues = [f"[{f.severidade}] {f.titulo} — {f.recomendacao}" for f in findings]
        from roboto.agents.review import aprovado_por_findings

        # gate de verificabilidade TAMBÉM no correct (era o furo: as PRs da câmera giravam aqui, sem
        # o gate). Bloqueador humano → needs-human + sai do loop; verificável segue a correção.
        aprovado, issues = await route_human_blockers(
            findings, issues, aprovado_por_findings(findings),
            github=github, store=store, run=run, pr_number=pr_number, now=moment,
        )
        return ReviewVerdict(approved=aprovado, issues=issues)

    try:
        head = await github.get_pr_head(pr_id)
        if not isinstance(head, Ok) or not head.value:
            raise RuntimeError(f"PR #{pr_number} sem branch head")
        branch = head.value
        await git.checkout_remote(branch)  # estado do PR na árvore ANTES de editar (B: seguro)

        # RE-CHECK de CI (poll-correct-ci): o poll disparou SÓ porque a CI virou vermelha num commit
        # JÁ avaliado. Aqui NÃO re-revisamos o doc — senão o juiz acha um bloqueador novo a cada
        # rodada, corrige, empurra (novo sha) e vira churn. Trata-se SÓ da CI (via triagem abaixo):
        # força o veredito aprovado p/ que apenas a CI decida o que fazer.
        ci_recheck = run.idempotency_key.startswith("poll-correct-ci")
        verdict = ReviewVerdict(approved=True, issues=[]) if ci_recheck else await _review_now()
        # CI VERMELHA é AUTORITATIVA (#233): lê o erro REAL (tsc/lint) e alimenta a correção — o
        # juiz lê só o diff e pode não ver o erro de tipo (deixou o #252 vermelho e "aprovado").
        cf = await github.check_failures(pr_id)
        # RESILIÊNCIA: um ERRO da API de checks (403 sem `Checks:read`, timeout) NÃO é "CI verde".
        # Antes `Err → ""` fazia o run afirmar "CI verde" e seguir — um erro de permissão disfarçado
        # de aprovação (achado no #318). Agora separamos "indisponível" de "sem falhas".
        ci_unknown = isinstance(cf, Err)
        ci_errs = cf.value if isinstance(cf, Ok) else ""
        ci_triada = False  # True quando a triagem removeu um vermelho ALHEIO (≠ CI verde)
        if ci_unknown:
            await store.append_session_event(
                run.tenant, run.id, "message", moment,
                text="⚠️ status de CI INDISPONÍVEL (não consegui ler os check-runs — confira a "
                     "permissão `Checks: read` do token). NÃO afirmo CI verde.",
            )

        # TRIAGEM de CI (o AGENTE faz o levantamento; a POLÍTICA decide): nem toda CI vermelha é
        # NOSSA. Vuln de dep pré-existente, erro de config de pipeline ou infra NÃO devem forçar
        # ESTE PR a consertar (flail/out-of-scope). Se não for do diff deste PR → abre issue
        # dedicada (dedup) ou escala, e remove o vermelho alheio do feedback. ROBOTO_CI_TRIAGE=0.
        if ci_errs and os.environ.get("ROBOTO_CI_TRIAGE", "1") not in ("0", "off", "false", "no"):
            diff_pr = await github.get_pr_diff(pr_id)
            diff_txt = diff_pr.value if isinstance(diff_pr, Ok) else ""
            triage = await triar_ci(ci_errs, changed_files_from_diff(diff_txt), diff_txt, gateway)
            if acao_ci(triage) != ACAO_CORRIGIR:
                ci_errs = ""  # não é nosso → não realimenta a correção com o vermelho alheio
                ci_triada = True  # neutralizamos um vermelho ALHEIO (não é "CI verde")
                if acao_ci(triage) == ACAO_ABRIR_ISSUE and triage.titulo:
                    aberta = await store.enqueue_effect(
                        run.tenant, run.id, "create_issue",
                        {"repo": run.repo, "title": f"[CI] {triage.titulo}",
                         "body": ci_issue_body(triage, run.repo, pr_number)},
                        f"ci-task:{run.repo}:{triage.dedup or triage.titulo}", moment,
                    )
                    texto = (
                        f"🔎 Triagem de CI: `{triage.categoria}` NÃO causado por este PR → "
                        + ("abri issue de follow-up" if aberta else "issue já aberta (dedup)")
                        + ". O vermelho é pré-existente; este PR não precisa consertar."
                    )
                else:
                    texto = (
                        f"🔎 Triagem de CI: `{triage.categoria}` (conf {triage.confianca}) não é "
                        "código deste PR → escala p/ humano (retry/ignorar); o PR não conserta."
                    )
                await store.append_session_event(
                    run.tenant, run.id, "message", moment, text=texto
                )

        if verdict.approved and not ci_errs:
            # honesto: "CI verde" só se REALMENTE leu e não havia falha; se a triagem removeu um
            # vermelho ALHEIO, diz isso; se não leu os checks, diz indisponível.
            ci_txt = (
                "CI alheia triada (issue aberta)" if ci_triada
                else "CI indisponível (não lida)" if ci_unknown
                else "CI verde"
            )
            await github.comment_pr(
                pr_id,
                f"✅ Correção: nada a ajustar — review aprovado ({ci_txt}).",
            )
            await store.append_session_event(
                run.tenant, run.id, "message", moment,
                text=f"✅ review aprovado + {ci_txt} — nada a corrigir",
            )
            # AUTO-MERGE (#370/#374/#376): o correct aprovou → só vira `approved=True` (o laço só
            # olha approved + mergeable AO VIVO; não usa os shas daqui). NÃO mexe em last_seen_sha/
            # reviewed_sha: quem os mantém é o poll (sha REAL) — antes eu gravava o get_pr_head, que
            # é o NOME DA BRANCH, corrompendo reviewed_sha e fazendo o poll re-revisar à toa.
            if os.environ.get("ROBOTO_AUTO_MERGE", "0") in ("1", "true", "yes"):
                prev_am = await store.get_pr_state(run.tenant, run.repo, pr_number)
                base_am = prev_am or PrState(
                    last_seen_sha="", last_activity_at=moment, reviewed_sha=""
                )
                # aprovação FRESCA = tentativa FRESCA: zera merge_tries (#382 B2). Sem isto, um PR
                # que já escalou (tries>=max) escala de novo na hora, sem nunca re-tentar o merge.
                await store.set_pr_state(
                    run.tenant, run.repo, pr_number,
                    dataclasses.replace(base_am, approved=True, merge_tries=0),
                )
            await store.set_state(run.id, RunState.DONE, moment)
            return

        # bound por PR: esgotou as tentativas e o PR SEGUE reprovado (CI vermelha OU review com
        # bloqueador) → para e escala p/ humano. Antes só escalava com `ci_errs`, então um juiz que
        # achava bloqueador novo a cada rodada (sem CI) re-disparava pra sempre (#254). O ganho da
        # auto-correção zera por falta de CONTEXTO, não de tentativas.
        prior = await store.count_correct_attempts(
            run.tenant, run.repo, str(pr_number), infra_markers=NAO_TENTATIVA_SINAIS
        )
        # disparo EXPLÍCITO do humano (cockpit) ignora o cap — o bound é anti-spam do POLLER e já
        # defere à "decisão humana"; re-disparar É essa decisão (ex.: consertei o harness). (#455)
        humano = run.idempotency_key.startswith("human-correct")
        if not humano and prior > _CORRECT_MAX_ATTEMPTS and (ci_errs or not verdict.approved):
            motivo = "a CI segue vermelha" if ci_errs else "o review ainda aponta bloqueadores"
            await github.comment_pr(
                pr_id,
                f"🚩 Correção parada após {_CORRECT_MAX_ATTEMPTS} tentativas — {motivo}. "
                f"Precisa de olhar humano.\n{BOT_MARKER}",
            )
            await store.append_session_event(
                run.tenant, run.id, "message", moment,
                text=f"🚩 bound de correção ({_CORRECT_MAX_ATTEMPTS}) atingido — escala p/ humano",
            )
            await store.set_state(run.id, RunState.FAILED, moment)
            return

        # motor corrige NA branch do PR: CI vermelha PRIMEIRO (autoritativa), depois o review
        issues = list(verdict.issues)
        if ci_errs:
            issues = [f"A CI do repo REPROVOU — corrija EXATAMENTE isto:\n{ci_errs}"] + issues
        prompt = _correct_prompt(run.repo, pr_number, workdir, issues)
        # DEGRAU DE ESCALONAMENTO (#242 Fatia 3): 1ª correção no modelo base; da 2ª em diante (não
        # convergiu), a correção sobe pro MODELO FORTE antes de bater o bound e escalar p/ humano.
        # `prior` conta as tentativas REAIS deste PR (inclui esta; desconta falhas de infra).
        _forte_default = "openrouter,anthropic/claude-sonnet-4.6"
        modelo_forte = os.environ.get("ROBOTO_STRONG_MODEL", _forte_default)
        # mesmo guard do ciclo de impl: id forte ausente do ccr → fallback p/ base (senão a 2ª
        # correção morreria com unrecognized_model). Conta de motor bypassa o ccr → pula o guard.
        _corr_reason: str | None = None
        _accts = getattr(engine, "_accounts", {})
        if not bypasses_ccr(modelo_forte, _accts):
            modelo_forte, _corr_reason = pin_or_fallback(
                modelo_forte, registered=registered_models()
            )
        if _corr_reason:
            await store.append_session_event(
                run.tenant, run.id, "message", moment, text="⚠️ " + _corr_reason,
            )
        model_corr = modelo_forte if (prior >= _CORRECT_ESCALATE_AT and modelo_forte) else ""
        if model_corr:
            await store.append_session_event(
                run.tenant, run.id, "message", moment,
                text=f"⚡ correção não convergiu no base ({prior}ª rodada) → MODELO FORTE.",
            )
        async def _corrige_turn(p: str, model: str | None) -> None:
            # UM turno do motor na correção: edita o repo, alimenta o feed e mede o token (L).
            # Reusado pelo resilient_commit p/ os hook-fixes (doc-sync/i18n), igual ao impl.
            await engine.start(
                RunSpec(
                    tenant=run.tenant, repo=run.repo, workdir=workdir, prompt=p, model=model or ""
                )
            )
            tin = tout = 0
            try:
                async for event in guarded_events(engine.events()):  # feed ao vivo no cockpit
                    if event.kind is EngineEventKind.MESSAGE and event.text:
                        await store.append_session_event(
                            run.tenant, run.id, "message", moment, text=event.text
                        )
                    elif event.kind is EngineEventKind.TOOL_CALL:
                        await store.append_session_event(
                            run.tenant, run.id, "tool_call", moment, tool=event.tool
                        )
                    elif event.kind is EngineEventKind.FINISHED:
                        tin, tout = event.tokens_in, event.tokens_out
            finally:
                # custo SEMPRE (inclusive em stall → acumulado do motor), com o modelo REAL — senão
                # o run de correct aparecia com custo 0 no cockpit.
                if not (tin or tout):
                    tin = getattr(engine, "tokens_in", 0) or 0
                    tout = getattr(engine, "tokens_out", 0) or 0
                if tin or tout:
                    await store.record_llm_call(
                        tenant=run.tenant, run_id=run.id, provider="openrouter",
                        model=model or "openrouter", tier="frontier",
                        tokens_in=tin, tokens_out=tout,
                        cost_usd=(tin + tout) / 1_000_000 * _COST_PER_MTOK, now=moment,
                    )

        await _corrige_turn(prompt, model_corr)
        # commit resiliente ao pre-commit hook (prettier/i18n/doc-sync): fonte ÚNICA com o ciclo de
        # impl (resilient_commit). Antes o correct SÓ tratava prettier → doc-sync/i18n matavam a
        # correção seca (PR #652 barrava no doc-sync sem nunca pedir o doc ao motor). (#455)
        # tipo de commit VÁLIDO no repo (lê o commitlint do alvo; `fix` se permitido/sem convenção)
        # — antes `fix(review):` era cravado e um commitlint com outros tipos podia rejeitá-lo.
        from roboto.app.repo_discovery import discover_commit_convention, safe_commit_type
        _ctype = safe_commit_type(discover_commit_convention(workdir), "fix")
        await resilient_commit(
            git=git, workdir=workdir,
            message=f"{_ctype}(review): corrige apontamentos (PR #{pr_number})",
            hook_turn=_corrige_turn,
            modelo_base=model_corr, modelo_fin=model_corr, modelo_forte=modelo_forte,
            store=store, run=run, now=moment,
        )
        leak = await _guard_secrets(  # H: antes do push (com a allowlist humana, #455)
            git, base, store=store, run=run, now=moment, allowlist=secret_allowlist
        )
        if leak:
            raise SecretLeakError(leak)  # correção vazou segredo → bloqueia (push nunca sai sujo)
        await git.strip_coauthors(base)  # garante 'sem co-autor' na correção também
        await git.push(branch)  # force-push atualiza o MESMO PR

        again = await _review_now(previas=list(verdict.issues))
        if ci_errs:
            # a CI re-roda async no commit novo; o poller re-avalia (bounded). Fica pendente.
            body = "🔁 Correção da CI aplicada — a CI vai re-rodar no novo commit."
            final = RunState.VERIFYING
        elif again.approved:
            body = "✅ Correção aplicada — review re-aprovado."
            final = RunState.VERIFYING
        else:
            body = "🔁 Correção aplicada; ainda restam pontos:\n- " + "\n- ".join(again.issues)
            final = RunState.FAILED
        await github.comment_pr(
            pr_id, body + f"\n\n_(correção do fleet, reviewer≠autor)_\n{BOT_MARKER}"
        )
        await store.set_state(run.id, final, moment)
    except Exception as exc:  # noqa: BLE001 — falha não pode deixar o run preso em RUNNING
        await store.set_state(run.id, RunState.FAILED, moment)
        # SEMPRE loga (stdout): o evento de sessão abaixo se perde quando a falha ocorre ANTES de
        # abrir sessão (ex.: git/checkout do PR) — aí o run falhava "mudo" (#correct sem evento).
        _log.warning("correct run=%s pr=%s falhou: %s", run.id, pr_number, exc)
        op = classify_provider_error(str(exc))  # billing/cota do provider → msg clara, não bug
        await store.append_session_event(
            run.tenant, run.id, "message", moment,
            text=op or f"⚠️ correção falhou: {exc}",
        )
