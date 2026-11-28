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
COPY --chown=roboto:roboto pyproject.toml ./
COPY --chown=roboto:roboto src ./src
COPY --chown=roboto:roboto migrations ./migrations
# SPA buildado no estágio `ui` (não versionado; gerado no build).
COPY --from=ui --chown=roboto:roboto /app/src/roboto/web/static ./src/roboto/web/static
RUN pip install -e .

# Motor Claude Code (OPCIONAL): por default a imagem é só o orquestrador (enxuta, prod). Ligue com
# `--build-arg WITH_ENGINE=1` p/ rodar o impl localmente — instala Node + o CLI do Claude Code + o
# extra .[engine] (claude-agent-sdk). Com uma conta de assinatura (anthropic_subscription) + modelo
# "conta,claude-…" o run usa o CLAUDE_CODE_OAUTH_TOKEN e desliga o ccr (ver engines/auth.py).
ARG WITH_ENGINE=0
RUN if [ "$WITH_ENGINE" = "1" ]; then \
      apt-get update \
      && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
      && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
      && apt-get install -y --no-install-recommends nodejs \
      && npm install -g @anthropic-ai/claude-code \
      && pip install -e ".[engine]" \
      && pip install pipx && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install aider-chat \
      && rm -rf /var/lib/apt/lists/* ; \
    fi

USER roboto
# Sobe o daemon: servidor ASGI (cockpit web + webhook) + laços.
CMD ["python", "-m", "roboto"]
