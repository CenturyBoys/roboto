"""Driver de sessão INTERATIVA (co-piloto, trilha O Fatia 5) sobre o `ClaudeSDKClient`.

⚠️ **PoC — valida no ambiente com modelo (N2/N3).** Diferente do ciclo batch (`run_pr_cycle`, que
usa `query()` one-shot), aqui a sessão fica **viva**: o humano manda mensagens no meio (steer),
aprova/nega ferramentas e interrompe — tudo pelo cockpit, via `SessionHub`. NÃO é plugado no loop
default do `runtime` (precisa de motor+modelo reais e de PoC vivo antes); import do SDK é **lazy**
(não afeta o tier-1). A API segue a doc do Agent SDK (`ClaudeSDKClient`, `can_use_tool`).

Fluxo (per a pesquisa do SDK):
- `permission_mode="default"` + `can_use_tool` ⇒ cada ação que pede permissão vira uma
  **interação de aprovação** (D24); o callback **aguarda** o `Future` do hub até o humano decidir.
- após cada resposta (`receive_response` até o `ResultMessage`), o driver espera a próxima
  mensagem humana (`live.next_input()`) e reenvia com `client.query(...)` — mantém o contexto.
- `live.interrupt_requested` ⇒ `client.interrupt()`.
- mensagens/tool-calls viram `session_event` (feed ao vivo, Fatia 2); mapeia o `session_id` nativo.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from datetime import datetime

from roboto.app.session_hub import SessionHub
from roboto.engines.auth import resolve_engine_auth
from roboto.llm.providers import ProviderAccount
from roboto.orchestrator.model import Engine, Run
from roboto.orchestrator.store import Store

# Regra de NAVEGAÇÃO do motor (trilhas E/F): entender a topologia ANTES de propor/editar, com
# ferramenta semântica barata — não varrendo arquivo inteiro. Compartilhada pelos dois drivers
# (SDK e tmux) e pelo refino. Sem apóstrofos: o tmux injeta via --append-system-prompt entre aspas.
CODE_INTEL_RULE = (
    "Para entender o código, PREFIRA ferramentas eficientes nesta ordem: (1) code-intel (MCP) — "
    "document_symbols/workspace_symbols p/ a topologia, find_references/call_hierarchy p/ quem usa "
    "o que, blast_radius p/ o impacto; (2) ripgrep (`rg <termo>`) p/ buscar TEXTO/uso de um "
    "conceito. EVITE `grep`/`cat`/`find` via Bash e Read de arquivo inteiro — caros e lentos; use "
    "só quando rg/code-intel não bastarem. Entenda a estrutura ANTES de propor/editar."
)

# Regra de PR (#455/#644): quando o motor ABRE um PR na mão (gh pr create), o corpo DEVE linkar a
# issue com "Closes #N" — assim ela fecha sozinha no merge. Sem isso o fix entra mas a issue fica
# aberta (gap real: a #625 ficou aberta porque o PR #644 foi aberto no chat SEM o Closes). Vale pros
# dois drivers interativos (SDK + tmux); o PR aberto pelo harness já injeta o Closes (pr_cycle).
PR_RULE = (
    "Ao ABRIR um PR (gh pr create), inclua SEMPRE `Closes #<numero da issue em contexto>` no CORPO "
    "do PR — e o que fecha a issue automaticamente quando o PR for mergeado. NUNCA abra um PR de "
    "fix/feature sem esse link."
)


async def drive_session(
    store: Store,
    hub: SessionHub,
    *,
    run: Run,
    chat_id: str,
    workdir: str,
    now: Callable[[], datetime],
    model: str = "",
    accounts: dict[str, ProviderAccount] | None = None,
    mcp_servers: dict[str, object] | None = None,
    initial_prompt: str | None = None,
) -> None:
    # lazy: só o PoC do co-piloto precisa do SDK (tier-1 não importa isto)
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    # Reutiliza a sessão que o starter já abriu (evita corrida: o console precisa
    # enxergar a LiveSession na PRÓXIMA mensagem, antes deste task rodar). Se
    # ninguém pré-abriu, abre aqui.
    live = hub.get(run.id) or hub.open(run.id)

    # co-piloto CONVERSACIONAL (não agente autônomo): responde direto, lê o mínimo, não varre o repo
    # sem o humano pedir. `max_turns` é o teto por mensagem (evita o motor "não parar").
    copilot_system = (
        "Você é um co-piloto CONVERSACIONAL dentro do cockpit, ajudando a discutir e refinar a "
        "issue em contexto. Responda de forma DIRETA e CONCISA, como numa conversa. "
        "REGRA DE OURO: um 'ok', 'gostei', 'parece ótimo', 'obrigado' é CONVERSA, não ordem de "
        "investigar — responda em texto e PARE; nunca lance varredura a partir de concordância. "
        "Só leia o repositório quando o humano pedir algo que EXIJA (ex.: 'explique X', 'verifique "
        "Y') — e, mesmo assim, poucos passos (não varra o repo). Ao refinar: no máximo UMA "
        "pergunta por vez OU um trecho curto, e pergunte antes de ação grande. "
        + CODE_INTEL_RULE
        + " "
        + PR_RULE
    )
    # Refino é SÓ-LEITURA: o motor lê pra fundamentar a issue, mas NÃO implementa. Bloqueamos as
    # ferramentas de escrita/execução DE VERDADE (não só no prompt) — senão um "aplica a issue" no
    # chat faz o motor sair codando (Write/compilar), que não é o papel do refino (o "Aplicar na
    # issue" é um botão separado do cockpit, que grava o texto no GitHub).
    read_only = run.agent == "refine"
    blocked_tools = ["Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"]
    if read_only:
        copilot_system += (
            " ATENÇÃO: você está REFINANDO a issue, não implementando. Use só LEITURA "
            "(Read/Grep/Glob) pra fundamentar. NUNCA edite arquivos nem rode build/testes. Se o "
            "humano pedir pra 'aplicar' ou 'implementar', responda que o refino só PROPÕE o texto "
            "da issue — aplicar é um botão separado do cockpit."
        )

    # Motor fixo do PoC: sem isto o CLI cai num default (ex.: um "claude-opus-*" inexistente no
    # roteamento via ccr/OpenRouter), que derrubava a sessão do chat com erro de modelo. Default cai
    # no MOTOR do fleet (ROBOTO_ENGINE_MODEL, ex.: `max,sonnet`) antes do qwen: a sessão de
    # resolução conversa na MESMA conta do ciclo, não num provedor solto.
    model = (
        model
        or os.environ.get("ROBOTO_COPILOT_MODEL", "").strip()
        or os.environ.get("ROBOTO_ENGINE_MODEL", "").strip()
        or "qwen/qwen3-coder"
    )

    # AUTH por-run — a MESMA resolução do motor batch (`ClaudeCodeEngine._resolve_auth`). Sem isto o
    # co-piloto abria o SDK SEM credencial: ambiente limpo (sem ccr global nem OAuth) → "Not logged
    # in · Please run /login". Assinatura (`max,sonnet`) → OAuth + modelo pelado; legado (qwen) →
    # aponta pro ccr das vars ROBOTO_CCR_*. O `env` vai no ClaudeAgentOptions (precede o herdado).
    _auth = resolve_engine_auth(model, accounts or {})
    engine_model = _auth.model or None
    if not _auth.env_set and not _auth.env_unset:
        engine_env: dict[str, str] = {}
        _ccr = os.environ.get("ROBOTO_CCR_BASE_URL", "").strip()
        if _ccr:
            engine_env["ANTHROPIC_BASE_URL"] = _ccr
            engine_env["ANTHROPIC_AUTH_TOKEN"] = os.environ.get("ROBOTO_CCR_AUTH_TOKEN", "")
    else:
        engine_env = dict(_auth.env_set)
        for _k in _auth.env_unset:
            if _k != "ANTHROPIC_BASE_URL":  # "" confundiria o CLI; o env herdado já está limpo
                engine_env[_k] = ""

    # RETOMA a última sessão nativa do run (o refino / a mensagem anterior do chat): o motor volta
    # COM o contexto já lido, então responde DIRETO em vez de revarrer o repo do zero a cada
    # mensagem — era isso que estourava o `max_turns` e deixava o chat "empacado" sem resposta.
    resume: str | None = None
    for s in await store.sessions_for_execution(run.id):
        if s.native_session_id:
            resume = s.native_session_id  # pega a mais recente (a lista vem em ordem)

    # GATE SELETIVO de destrutivo: onde o Bash é liberado (resolução), NÃO limitamos o poder (ele
    # consolida/organiza issues via gh), mas EXIGIMOS confirmação antes de FECHAR/EDITAR/DELETAR
    # (gh/git/rm) — reusa a interação D24 (o humano dá "sim" no chat). Leitura/criação flui livre.
    # Refino é read-only (Bash bloqueado) → não precisa de gate; segue fluido (bypassPermissions).
    can_use_tool = None
    if not read_only:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        from roboto.app.approval_gate import make_approval_callback
        from roboto.app.resolve_gate import is_destructive

        _approve = make_approval_callback(
            store=store, live=live, tenant=run.tenant, execution_id=run.id, now=now,
        )

        async def can_use_tool(
            tool_name: str, tool_input: dict[str, object], _ctx: object
        ) -> object:
            destrutivo, _resumo = is_destructive(tool_name, dict(tool_input or {}))
            if not destrutivo:
                return PermissionResultAllow()  # leitura/criação/aditivo → sem fricção
            decision = await _approve(tool_name, dict(tool_input or {}))  # destrutivo → pede OK
            if decision.allow:
                return PermissionResultAllow()
            return PermissionResultDeny(message=decision.reason or "negado pelo humano")

    def _build_options(resume_id: str | None) -> ClaudeAgentOptions:
        # Sem Bash (refino): bypassPermissions = leitura fluida. Com Bash (resolução): "default" +
        # can_use_tool → o gate seletivo roda (só o destrutivo pede OK; o resto flui igual).
        return ClaudeAgentOptions(
            cwd=workdir,
            permission_mode="bypassPermissions" if can_use_tool is None else "default",
            can_use_tool=can_use_tool,
            system_prompt=copilot_system,
            # teto por mensagem: alto o bastante pra uma resposta real (ler pontual + responder) sem
            # empacar, mas ainda um backstop contra runaway. Com `resume`, raramente chega perto.
            max_turns=24,
            model=engine_model,
            env=engine_env,
            mcp_servers=mcp_servers,
            resume=resume_id,
            disallowed_tools=blocked_tools if read_only else [],
        )

    # 1ª mensagem do humano (quando a sessão é aberta sob demanda pelo chat) semeia
    # o turno; sem ela, cai no prompt padrão de trabalhar a issue.
    prompt = initial_prompt or (
        f"Trabalhe a issue {run.issue_id} do repo {run.repo} (cwd {workdir})."
    )
    native_mapped = False
    try:
        # `resume` aponta pra uma conversa em DISCO do Claude Code; um rebuild/restart do container
        # apaga esses arquivos e deixa o id órfão ("No conversation found"), o que derrubava o chat
        # inteiro. Se o resume falhar, cai pra sessão NOVA em vez de morrer.
        client = ClaudeSDKClient(options=_build_options(resume))
        try:
            await client.connect()
        except Exception:  # noqa: BLE001 — resume órfão (rebuild) / falha de conexão
            if resume is None:
                raise
            client = ClaudeSDKClient(options=_build_options(None))
            await client.connect()

        # Vigia concorrente: corta o motor NO INSTANTE em que o humano pede interromper/encerrar
        # — fora do loop de stream (prioridade máxima; não espera a próxima mensagem chegar).
        async def _controls() -> None:
            while True:
                await live.wait_control()
                try:
                    await client.interrupt()
                except Exception:  # noqa: BLE001 — interrupt pode não ter nada rodando
                    pass
                if live.ended:
                    return
                live.clear_interrupt()  # interrupção tratada; segue vigiando

        watcher = asyncio.create_task(_controls())
        try:
            while True:
                await client.query(prompt)
                async for message in client.receive_response():
                    name = type(message).__name__
                    # mapeia a sessão nativa -> interna (D23) assim que o id aparece
                    native = str(getattr(message, "session_id", "") or "")
                    if native and not native_mapped:
                        session = await store.create_session(
                            run.tenant, run.id, Engine.CLAUDE_CODE, now()
                        )
                        await store.set_native_session(session.id, native, now())
                        native_mapped = True
                    if name == "AssistantMessage":
                        for block in getattr(message, "content", []) or []:
                            if hasattr(block, "text"):
                                await store.append_session_event(
                                    run.tenant, run.id, "message", now(), text=str(block.text)
                                )
                            elif hasattr(block, "name"):  # tool_use
                                await store.append_session_event(
                                    run.tenant, run.id, "tool_call", now(), tool=str(block.name)
                                )
                if live.ended:  # encerrar pedido durante o turno: sai já
                    break
                # turno concluído: espera a próxima mensagem (steer); None = encerrar
                nxt = await live.next_input()
                if nxt is None:
                    break
                prompt = nxt
        finally:
            watcher.cancel()
            await client.disconnect()
    finally:
        hub.close(run.id)
