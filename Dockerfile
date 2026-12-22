# Imagem do roboto (D1: containerizado). Multi-stage: o estágio Node (build do SPA) fica FORA da
# imagem final — ela leva só o Python slim + deps (de wheels, sem toolchain) + código + SPA.

# Estágio 1: builda o cockpit React (trilha O). O vite escreve em /app/src/roboto/web/static.
FROM node:24-slim AS ui
WORKDIR /app/web/ui
COPY web/ui/package.json web/ui/package-lock.json ./
RUN npm ci
COPY web/ui ./
RUN npm run build

# Estágio 2: runtime Python mínimo (slim; deps vêm de wheels manylinux, sem compilar nada).
FROM python:3.11-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# git é obrigatório: o orquestrador clona/commita/abre PR via SubprocessGit e instala o hook
# anti-co-author no boot. Sem ele o daemon morre no boot (FileNotFoundError: 'git').
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Cria o usuário ANTES e copia já com dono certo (sem `chown -R`, que duplicaria camadas).
RUN useradd --create-home roboto

# Motor de coding: por DEFAULT a imagem é COMPLETA (WITH_ENGINE=1) — Node + CLI do Claude Code +
# claude-agent-sdk (motor Claude, assinatura via CLAUDE_CODE_OAUTH_TOKEN) + aider (litellm, via pipx).
# Imagem sem motor é só pra cockpit deliberadamente sem execução: `--build-arg WITH_ENGINE=0` (aí o
# preflight avisa e os laços de reivindicação não sobem — nunca reivindica run que não roda).
# ANTES do COPY src de propósito: independe do código → fica em CACHE (mudar .py não reinstala tudo).
ARG WITH_ENGINE=1
# Browsers do Playwright num path COMPARTILHADO e world-readable: o engine roda como `roboto` (não
# root), mas o `playwright install` roda como root no build — sem isto os browsers iriam p/ /root e
# o roboto não leria. O MCP (@playwright/mcp) e o preflight leem daqui via PLAYWRIGHT_BROWSERS_PATH.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN if [ "$WITH_ENGINE" = "1" ]; then \
      apt-get update \
      && apt-get install -y --no-install-recommends curl ca-certificates gnupg gettext-base \
      && curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
      && apt-get install -y --no-install-recommends nodejs \
      && corepack enable \
      && curl -fsSL https://download.docker.com/linux/static/stable/x86_64/docker-27.3.1.tgz \
         | tar -xz -C /usr/local/bin --strip-components=1 docker/docker \
      && curl -fsSL https://github.com/cli/cli/releases/download/v2.63.2/gh_2.63.2_linux_amd64.tar.gz \
         | tar -xz -C /usr/local/bin --strip-components=2 gh_2.63.2_linux_amd64/bin/gh \
      && npm install -g @anthropic-ai/claude-code @musistudio/claude-code-router@1.0.73 \
         @playwright/mcp playwright \
      && npx playwright install --with-deps chromium \
      && chmod -R a+rX /opt/ms-playwright \
      && pip install claude-agent-sdk \
      && pip install pipx && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install aider-chat \
      && rm -rf /var/lib/apt/lists/* ; \
    fi

# /work: onde o motor clona os repos-alvo e edita (dono roboto — o daemon roda como roboto e precisa
# gravar aqui; o clone em si é feito no boot, ver app/workspace.py). Layer barato e cacheável.
RUN mkdir -p /work && chown roboto:roboto /work
# ~/.claude/projects: onde o Claude Code grava as CONVERSAS (os .jsonl que o `resume` da sessão
# interativa precisa). Criamos DONO roboto no build p/ o volume nomeado herdar o dono (igual /work) —
# sem isto o volume nasce root e o motor (roboto) não grava. Persistir isto faz o contexto da sessão
# (conversar direto com quem trabalha) SOBREVIVER a rebuild; sem o volume, todo rebuild zerava.
RUN mkdir -p /home/roboto/.claude/projects && chown -R roboto:roboto /home/roboto/.claude

COPY --chown=roboto:roboto pyproject.toml ./
COPY --chown=roboto:roboto src ./src
COPY --chown=roboto:roboto migrations ./migrations
# fleet skills (Trilha C): o motor as descobre em ~/.claude/skills (ver entrypoint). Antes só a
# imagem PoC copiava fleet → em PRODUÇÃO as skills do roboto não existiam (gap de agnosticismo P0.3).
COPY --chown=roboto:roboto fleet ./fleet
# bootstrap poliglota (lê os manifestos do repo-alvo e instala deps/toolchain por ecossistema). Antes
# só rodava no PoC → em produção repo não-JS ficava sem deps. O daemon o roda após clonar (runtime).
COPY --chown=roboto:roboto poc/bootstrap.sh ./scripts/bootstrap.sh
# ccr (template do router → OpenRouter) + entrypoint que o sobe antes do daemon.
COPY --chown=roboto:roboto docker/ccr.config.json ./docker/ccr.config.json
COPY docker/engine-entrypoint.sh /usr/local/bin/engine-entrypoint.sh
RUN chmod +x /usr/local/bin/engine-entrypoint.sh
# SPA buildado no estágio `ui` (não versionado; gerado no build).
COPY --from=ui --chown=roboto:roboto /app/src/roboto/web/static ./src/roboto/web/static
RUN pip install -e .

USER roboto
# Entrypoint sobe o ccr (se WITH_ENGINE + OPENROUTER_API_KEY) e então roda o CMD via exec.
ENTRYPOINT ["/usr/local/bin/engine-entrypoint.sh"]
# Sobe o daemon: servidor ASGI (cockpit web + webhook) + laços.
CMD ["python", "-m", "roboto"]
