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
  # guarda o endpoint do ccr em vars PRÓPRIAS (ROBOTO_CCR_*) — NÃO em ANTHROPIC_BASE_URL global.
  # Exportar ANTHROPIC_BASE_URL globalmente SEQUESTRAVA todo run pro ccr (inclusive os de
  # assinatura): o "desligar" por-run via options.env só sobrescreve com string vazia, que o CLI
  # NÃO trata como ausente → continuava falando com o ccr (token interno → 401). Deixando o env
  # herdado LIMPO, o motor seta o endpoint POR-RUN: ccr só p/ modelo OpenRouter; assinatura = OAuth.
  export ROBOTO_CCR_BASE_URL="${ROBOTO_CCR_BASE_URL:-http://127.0.0.1:3456}"
  export ROBOTO_CCR_AUTH_TOKEN="${ROBOTO_CCR_AUTH_TOKEN:-sk-ccr-noop}"
  unset ANTHROPIC_BASE_URL ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN
  # O ccr instala um SEQUESTRO em ~/.claude/settings.json (env.ANTHROPIC_BASE_URL=ccr + apiKeyHelper)
  # que força TODO `claude` pro ccr — precedência sobre o env, inclusive em runs de ASSINATURA → 401
  # eterno. E ele REESCREVE o arquivo durante a operação (um `rm` no boot não basta). Solução robusta:
  # aponta o settings.json pra /dev/null (symlink) — o ccr escreve no vazio, o claude lê vazio → sem
  # sequestro, PERMANENTE. Roteamos POR-RUN via env (não usamos a integração ccr↔claude; só o proxy).
  _cdir="${HOME:-/home/roboto}/.claude"
  mkdir -p "$_cdir"
  rm -f "$_cdir/settings.json"
  ln -sf /dev/null "$_cdir/settings.json"
  echo "[ccr] no ar em $ROBOTO_CCR_BASE_URL — settings.json→/dev/null (anti-sequestro); roteamento por-run"
fi

# fleet skills (Trilha C / P0.3): expõe fleet/skills ao MOTOR em ~/.claude/skills (global) — o
# Claude Code as descobre por progressive disclosure, ALÉM das skills do próprio repo-alvo no cwd
# (precedência repo > roboto: as do repo são específicas, o motor prefere pela description). Antes só
# o PoC fazia isto → em produção o motor não tinha as skills do roboto. O symlink de skills é
# independente do settings.json→/dev/null acima (aquele é anti-sequestro do ccr, não toca skills).
if [ -d /app/fleet/skills ]; then
  mkdir -p "${HOME:-/home/roboto}/.claude"
  ln -sfn /app/fleet/skills "${HOME:-/home/roboto}/.claude/skills"
  echo "[skills] fleet ligadas em ~/.claude/skills: $(ls /app/fleet/skills | tr '\n' ' ')"
fi

# gh (GitHub CLI): o motor em sessão de RESOLUÇÃO usa `gh` p/ REGISTRAR a decisão (comentar/fechar a
# needs-human, abrir follow-up verificável). gh lê o token de GH_TOKEN — herdamos do GITHUB_API_TOKEN
# do fleet (mesma conta do ciclo). NUNCA ecoamos o segredo; só sinalizamos presença/ausência.
if command -v gh >/dev/null 2>&1; then
  if [ -n "${GH_TOKEN:-}" ] || [ -n "${GITHUB_API_TOKEN:-}" ]; then
    export GH_TOKEN="${GH_TOKEN:-$GITHUB_API_TOKEN}"
    echo "[gh] autenticado via GH_TOKEN (registro da decisão na sessão de resolução)"
  else
    echo "[gh] sem GITHUB_API_TOKEN — gh instalado mas NÃO autenticado"
  fi
fi

exec "$@"
