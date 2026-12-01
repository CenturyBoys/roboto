#!/bin/sh
# Entrypoint da imagem: sobe o ccr (claude-code-router) — proxy que traduz a API Anthropic do motor
# Claude Code para a OpenRouter — e só então roda o comando real (`python -m roboto`) via exec.
#
# Só age quando o ccr está instalado (imagem WITH_ENGINE) E há OPENROUTER_API_KEY. Na imagem enxuta
# (sem motor) ou sem a key, é no-op: cai direto no exec. Assim o mesmo entrypoint serve as duas.
set -e

if command -v ccr >/dev/null 2>&1 && [ -n "${OPENROUTER_API_KEY:-}" ]; then
  mkdir -p "$HOME/.claude-code-router"
  # injeta a OPENROUTER_API_KEY no template (o config.json fica com a chave resolvida)
  envsubst < /app/docker/ccr.config.json > "$HOME/.claude-code-router/config.json"
  # sobe o ccr (porta 3456) com RETRY até a porta responder — o `ccr start` às vezes race no boot
  i=0
  while [ "$i" -lt 30 ]; do
    if curl -s -o /dev/null http://127.0.0.1:3456 2>/dev/null; then break; fi
    ccr start >/tmp/ccr.log 2>&1 &
    sleep 1
    i=$((i + 1))
  done
  # aponta o motor Claude Code para o ccr. CLI p/ endpoint CUSTOM usa ANTHROPIC_AUTH_TOKEN (bearer,
  # sem validar formato); ANTHROPIC_API_KEY é a chave Anthropic REAL (o CLI valida → "Not logged in"
  # com um valor noop). Então: seta AUTH_TOKEN e TIRA API_KEY/OAUTH (a auth real é a OPENROUTER no ccr).
  export ANTHROPIC_BASE_URL="${ANTHROPIC_BASE_URL:-http://127.0.0.1:3456}"
  export ANTHROPIC_AUTH_TOKEN="${ANTHROPIC_AUTH_TOKEN:-sk-ccr-noop}"
  unset ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN
  echo "[ccr] no ar em $ANTHROPIC_BASE_URL — motor Claude Code → OpenRouter"
fi

exec "$@"
