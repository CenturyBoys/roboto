"""Montagem determinística dos MCP servers por agente (F/H).

O `code-intel` (navegação semântica verificada = menos token, F) vale para TODOS os agentes.
A **busca web** (Tavily) é **exclusiva do refino** (least-privilege, H): quem implementa não
navega a internet; quem **refina/define** a issue, sim — para fundamentar com fontes externas
quando o texto e o repo não bastam (ver #203). Por que MCP e não `WebSearch` nativo: os modelos
vão via ccr→OpenRouter, e `WebSearch` é tool server-side da Anthropic — não funciona fora da API
dela. Esta função é **pura** (sem I/O): o glue (`runtime`) só a chama; o teste cobre o roteamento.
"""

from __future__ import annotations

# NOTA (#230, experimento 2026-11-04): testamos `alwaysLoad:true` (code-intel NÃO-deferido) — o
# devstral AINDA deu code_intel=0. A causa é PREFERÊNCIA do modelo, não a deferência. Revertido:
# alwaysLoad custava +tokens (catálogo upfront) sem ganho. Code-intel segue harness-driven.
_CODE_INTEL: dict[str, object] = {"command": "code-intel-mcp"}


def build_mcp_servers(
    *, code_intel: bool, tavily_key: str = "", web: bool = False, browser: bool = False
) -> dict[str, object] | None:
    """MCP servers do agente. `web=True` + `tavily_key` → Tavily (busca web). `browser=True` →
    Playwright MCP: o motor SOBE o serviço (dev server pelo shell) e NAVEGA nele (localhost) p/ ver
    o que acontece — reproduzir bug de browser, checar header, screenshot, console. Headless +
    chromium + --no-sandbox (roda em container). Empurra a fronteira de verificabilidade.

    Sem key, `web` é ignorado silenciosamente (degrada para "sem busca", não quebra o refino).
    Retorna `None` quando nenhum server se aplica (o SDK trata como "sem MCP").
    """
    servers: dict[str, object] = {}
    if code_intel:
        servers["code-intel"] = dict(_CODE_INTEL)
    if browser:
        # @playwright/mcp pré-instalado global (Dockerfile) → npx usa o local. chromium vem do
        # PLAYWRIGHT_BROWSERS_PATH (ENV da imagem, herdado pelo subprocesso do MCP).
        servers["playwright"] = {
            "command": "npx",
            "args": [
                "-y", "@playwright/mcp", "--headless", "--browser", "chromium", "--no-sandbox",
            ],
        }
    if web and tavily_key:
        # `tavily-mcp` é pré-instalado global na imagem (Dockerfile) → npx usa o local, sem baixar
        # em runtime (determinismo: não depende de rede no 1º uso do refino).
        servers["tavily"] = {
            "command": "npx",
            "args": ["-y", "tavily-mcp"],
            "env": {"TAVILY_API_KEY": tavily_key},
        }
    return servers or None
