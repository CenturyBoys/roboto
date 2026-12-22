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

## Conectar a assinatura pelo cockpit (OAuth PKCE direto)

Em *Contas e modelos* → **"Conectar assinatura Claude"** o cockpit faz um **fluxo OAuth 2.0 PKCE
direto** contra a Anthropic — **não depende mais do CLI `claude`** nem de ler a tela do
`claude setup-token`. O fluxo:

1. **Abra o link** que o cockpit gera (endpoint `https://claude.ai/oauth/authorize` com
   `response_type=code`, `code_challenge_method=S256`, `state` e o `redirect_uri` da Anthropic).
2. **Autorize** com a conta Anthropic do bot.
3. **Cole o código** que a página de callback exibe (ela costuma mostrar `CODE#STATE` — pode colar
   o valor inteiro; o cockpit separa o `#state` sozinho).

O cockpit então troca o código pelo token durável (`sk-ant-oat…`) no endpoint de token
(`https://console.anthropic.com/v1/oauth/token`, grant `authorization_code` + o `code_verifier`
PKCE) e salva como conta `anthropic_subscription`. Como é tudo HTTP direto, **funciona inclusive na
imagem cockpit-only** (sem o motor instalado).

> Isso substitui o antigo screen-scraping do `claude setup-token` num PTY, que quebrou no Claude CLI
> 2.1.335 (URL truncada + token mascarado na tela). O **fallback manual** segue valendo: se preferir,
> rode `docker compose run --rm app claude /login` (seção *Setup*) para semear a credencial do bot
> direto no volume.

## Aplicar config que exige restart

Algumas configs — o **motor** (`ROBOTO_ENGINE`), o **code forge**, a **origem das issues** e o
**de→para de status** dos SaaS — são instanciadas no **boot** do daemon. Trocá-las no cockpit
**persiste** no `app_config`, mas só vale no **próximo boot**: o card mostra o indicador
**"· exige restart"** enquanto o valor salvo diferir do que está em execução.

Para aplicar sem reiniciar o Docker à mão, use o botão **"Reiniciar para aplicar"** (no card do
motor/forge/origem e no aviso de "nenhum motor configurado"). Ele chama `POST /restart`, que **encerra
o processo**; como o `app` roda com `restart: unless-stopped` (ver `docker-compose.yml`), o Docker o
**traz de volta no boot já lendo a config salva**. A UI mostra "Reiniciando o daemon… aguarde", sonda
`/healthz` até o daemon voltar e **recarrega** a página sozinha.

O encerramento é **abrupto de propósito** (é um reinício): os runs em voo viram **zumbis** e o
**stall-watchdog os re-enfileira** no boot — nada se perde, só volta para a fila.
