# Assinatura do fleet — seat dedicado (não desloga seus dispositivos)

O fleet pode usar **assinatura Anthropic (Claude Max/Pro)**, **assinatura OpenAI (ChatGPT/Codex)** e
**API direta** ao mesmo tempo (contas em `PROVIDER_ACCOUNTS`, escolhidas por prefixo de modelo). Só a
**assinatura Anthropic** tinha um efeito colateral: o container renovava o token OAuth e, como o
`refreshToken` **rotaciona a cada refresh**, invalidava a sessão dos seus outros computadores.

## Causa (resumo)

Assinatura OAuth é **linhagem única**: existe um `refreshToken` vivo por vez. Antes, o container lia e
renovava o `~/.claude/.credentials.json` **do seu host** — ao rotacionar, o token guardado no seu laptop
morria e a Anthropic te deslogava. (API direta e assinatura OpenAI/Codex **não** têm esse efeito: API
key não rotaciona, e o Codex gerencia a própria credencial.)

## Solução — seat dedicado (A)

O daemon usa uma **conta de assinatura PRÓPRIA do bot**, numa linhagem que ele **possui e renova
sozinho**, sem nunca tocar no seu `~/.claude`:

- `~/.claude` do container é um **volume nomeado** (`bot_claude`) — não o seu diretório do host (que
  **não é mais montado**).
- `ROBOTO_CLAUDE_CREDENTIALS_FILE` **==** `ROBOTO_CLAUDE_TOKEN_CACHE` → o container lê e **regrava o
  mesmo arquivo** a cada refresh: linhagem única, sem divergência host/cache. Ao regravar, só os 3
  campos OAuth mudam — `scopes`/`subscriptionType` do CLI são **preservados**.

Resultado: o bot rotaciona **a linhagem dele**; o seu laptop rotaciona **a sua**. Zero colisão — logar
no fleet não desloga mais seus dispositivos — **e** sem perder disponibilidade quando seu PC dorme (o
seat original do host-dependente morria de madrugada; este não depende do seu host).

## Setup (uma vez)

1. **Semear a credencial do bot** no volume, logando com a conta Anthropic **do bot** (não a sua):
   ```bash
   docker compose run --rm app claude /login
   ```
   Isso grava `/home/roboto/.claude/.credentials.json` dentro do volume `bot_claude`.
2. **Registrar a conta** `anthropic_subscription` do bot em `PROVIDER_ACCOUNTS` (cockpit → *Contas e
   modelos*, ou env). O `oauth_token` é sincronizado da credencial no 1º tick; o importante é a conta
   existir com `kind: anthropic_subscription`.
3. `docker compose up -d app`. O preflight deve mostrar `✓ motor (claude_code): CLI presente`; o tick
   de token-sync renova a linhagem do bot sem tocar na sua.

> O volume `bot_claude` sobrevive a rebuild. Perder o volume = refazer o `claude /login` do bot.
> Para cifrar os tokens no `app_config` em repouso, ver [`issue-providers.md`](issue-providers.md)
> (`ROBOTO_SECRET_KEY`).
