# Tutorial do operador — como usar o fleet

Para quem **opera** o Potter: subir, acompanhar e comandar o fleet. Não precisa mexer no código.

## 1. Pré-requisitos

- **Docker** + **docker compose**.
- Credenciais no `poc/.env.poc` (copie de `poc/.env.poc.example`): `GITHUB_API_TOKEN` (Contents+Issues+PR
  RW no repo-alvo), `OPENROUTER_API_KEY`, `TARGET_REPO_URL`/`ROBOTO_DEFAULT_REPO`, `CONSOLE_TOKEN`.

!!! tip "Guia completo de credenciais"
    Passo a passo de cada token está em `poc/TUTORIAL.md`.

## 2. Subir o fleet (PoC)

```bash
docker compose -f poc/compose.poc.yml --env-file poc/.env.poc up --build
```

Sobe: Postgres + daemon (cockpit + motor Claude Code via ccr→OpenRouter) + clona o repo-alvo em
`/work`. O container aplica as migrations sozinho.

- **Cockpit:** <http://localhost:8090> (conecte o agente no sidebar — veja abaixo).
- **Terminal web** (tmux do container): <http://localhost:7681>.

## 3. O cockpit — torre de controle

O cockpit é uma **torre de controle**: um **sidebar à esquerda** com a seção **AGENTES** no topo e a
navegação logo abaixo. Cada "agente" é um **backend Potter** ao qual você se conecta — você pode
pilotar **vários** do mesmo PWA e alternar entre eles.

- **Conectar:** `+ conectar` (no cabeçalho de AGENTES) abre um diálogo com **URL do backend** (vazio
  = este servidor), **rótulo** e **token** (`CONSOLE_TOKEN`). O cockpit **testa** a conexão antes de
  salvar; credencial/URL ruim não vira conexão fantasma. *(Login por usuário/senha e Google chega no
  próximo corte — ele só vai **emitir** esse token.)*
- **Trocar de agente:** clique no item no sidebar. Um **ponto de saúde** (verde/âmbar/vermelho) mostra
  cada backend online/setup/offline; a barra amarela à esquerda marca o ativo. A barra de contexto do
  painel repete **qual agente você está pilotando** (e no celular, o topo também).
- **Token:** fica no diálogo de conexão; pra trocar o da conexão ativa, use **Configurações** no
  rodapé do sidebar.

As **views** (abaixo) são sempre as do agente ativo:

| View | O que faz |
|---|---|
| **Monitor** | saúde da frota num golpe: ativos / fila / falhas / dead-letters, orçamento do mês e runs por estado (auto-refresh). |
| **Execuções** | torre de controle: estado de cada run (cards-resumo + filtros). Clique p/ o detalhe (feed ao vivo, diff do PR, custos, risco, chat). No feed, cada **fase** (refine/impl/correct) mostra **rótulo, estado e custo por fase**; a fase em voo que ainda não emitiu evento aparece como **card-placeholder** (não "some"). |
| **Issues** | lista as issues do repo-alvo; abre o detalhe pra refinar/implementar. |
| **Interações** | perguntas do motor que precisam de você (HITL). |
| **Custos** | tokens e $ por execução/modelo. |
| **Revisar PR** | **lista os PRs abertos** (clique p/ revisar) ou digite o nº; se reprova, aparece **🔧 Corrigir conforme o review**. |

### 3b. Frota — conversas no rail (#388/#389)

A navegação é **centrada em conversas**, como um app de mensagens:

- **Abre na HOME:** ao entrar, a área principal é uma **tela de boas-vindas** limpa (logo + nome) com
  uma dica — o cockpit **não** abre a Frota sozinho; você **escolhe no menu** o que ver.
- **"Frota" é expansível:** clicar no item **Frota** no menu abre/fecha a **lista de conversas** (uma
  por issue/épico) ali no rail. A 1ª entrada é **"Visão geral da frota"** (o painel de busca/filtros);
  depois vêm as conversas, com as que **"precisam de você"/"ao vivo"** no topo. A conversa aberta fica
  destacada (barra + fundo). Clicar numa conversa abre a **thread** da issue na área principal — e o
  **1º card** mostra **título + descrição** da issue.
- **Rápido e sem piscar:** o mapa de issues é servido de um **snapshot em memória** no servidor
  (recomputado em segundo plano a cada ~30s), então Frota/Mapa carregam em milissegundos em vez de
  esperar o GitHub. O front faz **stale-while-revalidate**: pinta o último conhecido na hora (até num
  reload) e revalida por baixo — skeleton só no 1º uso sem cache. A tela **atualiza sozinha** (poll),
  **no lugar**, sem flicker.

## 4. O fluxo principal (issue → PR)

1. **Issues** → escolha uma → **Refinar com o motor** (o Claude lê o repo e propõe a issue
   fundamentada). Acompanhe no feed.
2. **📝 Aplicar** — grava o corpo refinado na issue. Pela **régua de autonomia**: no `free`/`normal`,
   um DoR que **passou no gate** aplica **sozinho** (baixo risco, reversível); no `careful` fica como
   proposta pro seu OK. Alto risco (merge/delete) é **sempre humano** (`ROBOTO_AUTONOMY`).
3. **▶ Implementar** — só com a issue **pronta (DoR)**. O motor coda, roda os checks e abre um **PR**
   em `develop`. Por dentro ele já **revisa (≠autor)** e **corrige** antes de te entregar.
4. **Revisar PR** / **Corrigir** — opcional, pra um PR específico.
5. **Merge** — é **seu** (gate humano). O fleet nunca mergeia sozinho.

!!! note "Gate de task"
    Uma task de **definição** (ADR/RFC, sem critérios) **não é codada** — o fleet avisa e fica em
    espera. Seu "done" é a spec aprovada.

## 5. Comandos por comentário — `@potter`

Em qualquer comentário de issue/PR do repo-alvo:

- `@potter refina` — dispara o refino.
- `@potter implementa` — dispara a implementação (se a issue estiver pronta).
- `@potter revisa` — revisa/corrige o PR.

O fleet **não precisa de conta de bot**: ele ignora os próprios comentários (marcador invisível) —
sem loop. Os comandos são lidos por **polling** (sem webhook).

## 6. Gatilhos automáticos

- **PR novo/commit** → após ~30 min estável (debounce), o fleet revisa; se reprova, corrige.
- **CI (check_suite) falhou** → o fleet antecipa a correção.

## 7. Acompanhando o estado

- Cada issue ganha uma label de estado: `status:in-progress` → `status:in-review` → `status:done`
  (ou `blocked`) — projetada automaticamente.
- No cockpit, **Auto-refresh** mantém a lista viva; o **feed** mostra cada passo do motor ao vivo.

## 8. Reverter (recuperação)

Deu problema num PR já entregue? No detalhe da execução, **↩️ Reverter PR** desfaz a mudança de forma
segura: o fleet abre um **PR de revert** (não mexe direto na base) e **reabre a issue** pra refazer.
O **merge do revert continua seu** — como todo merge. Se o revert conflitar, ele avisa no feed e **não
empurra nada**.

## 9. Conversar com o agente (timeline)

No detalhe de uma execução, a **Conversa com o agente** é uma linha do tempo única: as mensagens do
motor, as ferramentas que ele usou e as **aprovações pendentes** aparecem na ordem em que acontecem —
um só lugar, em vez de abas separadas.

- **Aprovar/recusar na hora:** quando o agente pede pra fazer algo que precisa do seu OK (ex.: `git
  push`), um cartão aparece ali mesmo com a ação e os argumentos — **✓ aprovar** ou **✕ recusar**
  (com um motivo opcional, que volta pro agente). É o mesmo canal do Telegram: a 1ª resposta vale.
- **Orientar (steer):** a caixa embaixo manda uma mensagem pro agente no meio do trabalho.
- **Interromper:** o botão **⛔ interromper** corta o run quando a sessão está viva.

## 10. Ajustar a higiene de ambiente (aba Comportamento)

A aba **Comportamento** do cockpit reúne os knobs de configuração do fleet. O card **Agente de
higiene** exibe e permite editar os quatro limiares do agente periódico que limpa o disco — sem
reiniciar o daemon:

| Campo | O que controla | Default |
|---|---|---|
| Limiar de disco para GC (%) | Uso de disco ≥ este % → roda GC do docker + reaper de worktrees | 85 % |
| Teto do build cache do Docker (GB) | Prune do build cache até ficar abaixo deste teto | 20 GB |
| Idade máxima de worktree/clone (dias) | Worktree sem uso há mais de N dias → recolhido | 7 dias |
| Intervalo do tick de higiene (s) | Com que frequência o agente verifica o disco | 1800 s |

Ao clicar **Salvar**, o valor persiste no `app_config` (sobrevive restart) e é aplicado ao
`os.environ` do daemon — os três primeiros campos valem no **próximo tick** (sem restart); o
intervalo vale no **próximo boot**.

O resultado da última limpeza aparece no painel **Monitor** como "🧹 Última limpeza: há X min ·
liberou Y GB" — confirmando que o agente atuou.

## 11. Login de assinatura Claude (motor)

Quando o motor usa a **assinatura** (não a API key), o cockpit sobe o `claude setup-token`, mostra um
**link de autorização** → você abre, autoriza e **cola o código** de volta. O link é extraído da saída
do CLI: o `claude_login` **remove os escapes de terminal** (CSI e o hyperlink **OSC 8** — o
`\x1b]8;;…\x07` que deixa o link clicável no terminal) antes de casar a URL, senão o `BEL` e a URL
duplicada vazavam pro link (viravam `%07…%1B]8;;`) e o navegador recusava. Se mesmo assim o link vier
estranho, dá pra logar direto no container: `docker compose exec app claude setup-token` e colar o
código no próprio terminal.
