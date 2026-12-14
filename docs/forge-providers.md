# Code forge — GitHub, GitLab, self-hosted (Trilha Q)

O **code forge** é onde vivem **git, Pull/Merge Requests, CI e webhooks** — distinto da **origem da issue**
(ver [`issue-providers.md`](issue-providers.md)). São eixos **ortogonais** (§8.7): dá pra ter a issue no Jira
e o PR no GitLab. Hoje o forge ativo é único por daemon, escolhido por config; **GitHub é o default e o
comportamento não muda** sem configurar nada.

## Forges suportados

| Forge | git/clone | PR | CI | webhook |
|---|---|---|---|---|
| `github` (default) | `github.com` / Enterprise | Pull Request | Actions / check-runs | `X-Hub-Signature-256` (HMAC) |
| `gitlab` | `gitlab.com` / self-managed | Merge Request | pipelines + jobs | `X-Gitlab-Token` (segredo plano) |

O mapeamento entre o modelo de cada forge e o nosso é **código determinístico** (`src/roboto/issues/gitlab_forge.py`,
`forge_urls.py`, `gitlab_webhook.py`), nunca decisão de LLM.

## Como escolher o forge

- Env: `ROBOTO_FORGE=github|gitlab` (default `github`). Vale no **próximo restart** (o daemon monta o forge no boot).
- Cockpit: card **"Code forge"** no Monitor (ao lado de "Origem das issues") — habilita cada forge **quando tem
  credencial** (senão "falta credencial"); a troca persiste no `app_config` e sinaliza "· exige restart".

## Credenciais (GitLab)

Todas opcionais; só precisam estar presentes para habilitar o GitLab. Persistem no `app_config`
(cifradas em repouso se `ROBOTO_SECRET_KEY` estiver setada — ver [`issue-providers.md`](issue-providers.md)).

| Env | Para quê | Onde obter |
|---|---|---|
| `GITLAB_TOKEN` | API (MR/pipelines/notes) **e** clone/push git | GitLab → User Settings → Access Tokens, escopo `api` (ou project/group token) |
| `GITLAB_HOST` | base do GitLab self-managed (default `https://gitlab.com`) | a URL da sua instância |
| `GITLAB_WEBHOOK_TOKEN` | valida o webhook (`X-Gitlab-Token`) | o *Secret token* configurado no webhook do projeto |
| `ROBOTO_FORGE_HOST` | host do clone/URLs (self-hosted/Enterprise); vazio = default do forge | a URL da instância |

O clone do GitLab usa o esquema `https://oauth2:<GITLAB_TOKEN>@<host>/<repo>.git` (o GitHub usa
`x-access-token`). O token do forge ativo é escolhido automaticamente (`active_forge_token`).

## Gerenciar repositórios & token pelo cockpit

O card **"Repositórios do fleet"** no Monitor (logo abaixo de "Code forge") controla **quais
repositórios** o fleet acompanha (poll, refino, PRs) e a **credencial git do forge** (token HTTPS
ou chave SSH/deploy key — ver o toggle de transporte abaixo).

- **Adicionar repos por origin (vários):** cole a origin no campo — aceita a URL do repo
  (`https://github.com/owner/repo`, com ou sem `.git`), a forma SSH (`git@github.com:owner/repo.git`)
  ou `owner/nome`. Clique **Adicionar** (ou Enter). O backend normaliza tudo para `owner/repo`
  canônico (grupos aninhados do GitLab — `group/sub/project` — são preservados). Dá pra adicionar
  quantos quiser; remova pelo **✕** de cada linha.
- **Repositório padrão:** marque **um** repo como padrão (★) — é o alvo default do refino.
- **Token do GitHub (PAT):** campo de senha para **setar ou rotacionar** o token git/API. Deixe **em
  branco para manter** o atual; quando há um configurado, o card mostra **"✓ definido"** (o segredo
  **nunca** é exibido de volta). O token persiste em `GITHUB_API_TOKEN` no `app_config`, cifrado em
  repouso quando `ROBOTO_SECRET_KEY` está setada.
- **Vale no próximo restart:** salvar persiste `ROBOTO_REPOS`/`ROBOTO_DEFAULT_REPO` (e o token) e
  sinaliza **"· exige restart"**; use o botão **Reiniciar para aplicar** — o daemon relê os repos no
  boot.

### Transporte git: HTTPS (token) × SSH (deploy key)

O card tem um **toggle de transporte** (clone/push):

- **HTTPS (token)** — o **padrão**. Com `ROBOTO_GIT_TRANSPORT` vazio/`https` o clone/push seguem
  byte-idênticos a hoje: o token vai embutido na URL (`https://x-access-token:<token>@github.com/...`).
- **SSH (deploy key)** — autentica com uma chave SSH em vez do token. Passo a passo:
  1. Selecione **SSH (deploy key)** no toggle.
  2. Clique **"Gerar nova chave SSH"** — o cockpit gera um par **Ed25519** no backend. A **privada**
     é persistida em `ROBOTO_SSH_PRIVATE_KEY` (selada em repouso quando `ROBOTO_SECRET_KEY` está
     setada — RNF3) e **nunca** é exibida/ecoada; o endpoint devolve **só a pública**. (Alternativa:
     "colar chave privada própria" — a pública é derivada dela.)
  3. **Copie a chave pública** e cadastre-a como **Deploy key** no repo (**com acesso de escrita** —
     o push exige escrita), ou como **SSH key** na sua conta do GitHub.
  4. **Salvar** persiste `ROBOTO_GIT_TRANSPORT=ssh` + sinaliza **"· exige restart"**.
  5. **Reiniciar para aplicar.** No boot, se o transporte é `ssh` e há chave privada, o daemon a
     materializa num arquivo **0600** em `/home/roboto/.ssh/id_fleet` e seta
     `GIT_SSH_COMMAND` — que cobre **clone E push** (o git herda o `os.environ`). A política de host
     key é **`accept-new`** (aceita na 1ª conexão e grava num `known_hosts` gravável; detecta troca
     de host key depois).

> **Regenerar invalida a chave antiga** (a Deploy key cadastrada para de funcionar) — o cockpit pede
> confirmação. No SSH o **token não é usado para o git** (a auth é a chave), mas segue valendo para as
> chamadas de **API** (PRs/issues).

## Testar um forge GitLab ao vivo (passo a passo)

1. Crie um projeto de teste no GitLab e um MR simples.
2. Exporte `ROBOTO_FORGE=gitlab`, `GITLAB_TOKEN=<pat>` (+ `GITLAB_HOST`/`ROBOTO_FORGE_HOST` se self-managed).
3. Configure um webhook no projeto (Merge request / Issue / Note / Pipeline events) com um *Secret token*;
   exporte o mesmo valor em `GITLAB_WEBHOOK_TOKEN`.
4. Reinicie o daemon. No cockpit, o card "Code forge" deve mostrar **GitLab** selecionável.
5. Rode um ciclo: o fleet clona, cria branch, dá push, abre o MR, lê o pipeline (CI), comenta e (gated por
   humano, D7) faz merge.

> Até aqui os adapters são exercitados em tier-1 via `httpx.MockTransport` (sem rede). A **validação com conta
> real** é o passo humano acima.

## O que é GitHub-only e o que virou agnóstico

A porta `PullRequestProvider`/`Forge` (`src/roboto/issues/port.py`) já era o seam; a Trilha Q adicionou o
adapter `GitlabForge`, o **seletor `ROBOTO_FORGE` + factory**, o transporte/clone por forge, a ingestão de
webhook por forge, a leitura de CI por pipelines/jobs, as credenciais e o construtor de URLs por forge. O
`SubprocessGit` é agnóstico (git é git). A **origem da issue** continua escolhida à parte por
`ROBOTO_ISSUE_PROVIDER`.

### Follow-ups
- `GitlabIssueProvider` (o GitLab também tem issues) — fora do escopo da Trilha Q; issue segue pela Trilha P.
- Validação end-to-end num projeto GitLab real (conta/credencial = passo humano).
