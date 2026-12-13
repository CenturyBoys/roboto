# Provedores de issue — configurar e testar (Jira / Monday / Trello)

Para quem **opera** o Potter: como escolher **onde as issues do fleet vivem** e como **testar ao
vivo** um provedor SaaS. A issue continua sendo **o registro** (D15/D20/D30); o que muda é **onde**
o registro mora. O mapeamento entre o modelo de cada provedor e o nosso **modelo canônico** é feito
por **código determinístico** (Trilha P), nunca por decisão de LLM.

!!! info "PRs sempre no GitHub (§8.7)"
    Trocar a origem das issues **não** muda os Pull Requests: origem da issue e Pull Request são
    coisas **ortogonais**. Em qualquer backend (até no Jira/Monday/Trello), os **PRs e o CI continuam
    no GitHub** — por isso o `GITHUB_API_TOKEN` (ou o GitHub App) continua obrigatório.

## 1. Os backends

Escolhido no boot por `ROBOTO_ISSUE_PROVIDER` (ou pelo cockpit, card **Origem das issues**):

| Backend | O que é |
| --- | --- |
| `github` | Issues no GitHub (**padrão**). Nenhuma credencial extra além do GitHub. |
| `native` | Issues no **nosso Postgres**, espelhadas como markdown versionado em `.roboto/issues/`. Roda **sem conta externa** (demo / on-prem). |
| `jira` | Issues no **Jira Cloud** (um issue `PROJ-123` por projeto). SaaS — exige credenciais. |
| `monday` | **Items** numa **board** do monday.com. SaaS — exige credenciais. |
| `trello` | **Cards** numa **board** do Trello. SaaS — exige credenciais. |

`github`/`native` ficam **sempre** selecionáveis. Cada SaaS só fica selecionável quando suas
credenciais estão configuradas (ver abaixo); sem credencial ele aparece no cockpit **desabilitado**
com o selo "falta credencial", e o backend recusa a troca com um erro claro.

## 2. Credenciais por provedor

As credenciais chegam por **variável de ambiente → config** (mesmo caminho do `GITHUB_API_TOKEN`) e
persistem no banco. **Nunca** coloque segredo no código. São **opcionais**: ausência só significa
"esse provedor não está configurado".

| Provedor | Env vars | Onde obter |
| --- | --- | --- |
| Jira | `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | `JIRA_BASE_URL` = o site (ex.: `https://suaempresa.atlassian.net`); `JIRA_EMAIL` = o e-mail da conta; `JIRA_API_TOKEN` = um **API token** criado em **id.atlassian.com → Security → API tokens** (auth é HTTP Basic: e-mail + token). |
| Monday | `MONDAY_API_TOKEN` | Em **monday.com → Administração → API** (ou no avatar → Developers): copie o **personal API token**. |
| Trello | `TRELLO_KEY`, `TRELLO_TOKEN` | Em **trello.com/app-key**: a **Key** fica na página; clique em **Token** para gerar o **Token** autorizado. |

Depois de preencher as env vars (ex.: no `poc/.env.poc`), **reinicie o daemon** — a origem é
escolhida no boot.

## 3. Testar UM provedor ao vivo

1. **Defina as credenciais** do provedor (seção 2) no ambiente do daemon.
2. **Selecione o provedor**: ou `ROBOTO_ISSUE_PROVIDER=<slug>` (`jira`/`monday`/`trello`) no
   ambiente, ou — já com as credenciais no ar — escolha o botão no card **Origem das issues** do
   cockpit (o botão deixa de estar desabilitado).
3. **Reinicie o daemon.** Confira no cockpit que a origem **em execução** virou o slug escolhido
   (o card mostra "em execução" × "salvo").
4. **Aponte o workspace.** O que o fleet chama de `workspace` muda por provedor:
    - **Jira:** a **chave do projeto** (ex.: `PROJ`).
    - **Monday:** o **id da board** (número).
    - **Trello:** o **id da board**.
   Ajuste o `ROBOTO_DEFAULT_REPO` / workspace do fleet para apontar ao projeto/board de teste.
5. **Crie uma issue de teste real** no seu workspace (um issue no Jira, um item no Monday, um card
   no Trello) e verifique que o fleet a lista/lê/comenta.

!!! note "Fixtures canônicas (referência, não um alvo ao vivo)"
    As suítes dos adapters semeiam **formas canônicas** de referência — `PROJ-1` (Jira), item `1001`
    (Monday), card `abc123` (Trello). Elas documentam o **formato** esperado do payload, mas **não**
    são issues reais: para um teste ao vivo, o operador cria o próprio issue/item/card no seu
    workspace e aponta o fleet para ele.

## 3.1 Ajustando o de→para de status (status real do seu board)

O fleet fala um vocabulário **canônico** de status; cada adapter traduz desse vocabulário para o
nome **nativo** do seu board (status do Jira, rótulo da coluna do Monday, nome da list do Trello).
O de→para que vem de fábrica usa nomes em **inglês** (`To Do`, `In Progress`, `Done`, …) — um board
real quase sempre difere disso (em português, com fases próprias). Quando os nomes não batem, o
status cai no fallback (`backlog`) e a projeção fica errada.

Para corrigir, informe o de→para do **seu** board por variável de ambiente. O valor é um **objeto
JSON** `{"nome-no-seu-board": "slug-canônico"}` (nome nativo → slug). Vale no **próximo restart**.

Os **slugs canônicos** válidos são: `backlog`, `to-do`, `in-progress`, `in-review`, `blocked`,
`waiting`, `done`, `failed`. Um slug fora dessa lista faz o daemon **falhar-rápido no boot** (erro
nomeando os válidos) — melhor barrar que projetar status errado em silêncio.

| Env var | Provedor | O que mapeia |
| --- | --- | --- |
| `JIRA_STATUS_MAP` | Jira | **nome do status** do workflow → slug |
| `MONDAY_STATUS_MAP` | Monday | **rótulo da coluna de status** → slug |
| `TRELLO_STATUS_MAP` | Trello | **nome da list** (o Trello não tem campo "status") → slug |

Exemplo (Jira em português):

```bash
JIRA_STATUS_MAP='{"A Fazer":"to-do","Em andamento":"in-progress","Concluído":"done"}'
```

Omitir a env var (ou deixá-la vazia) mantém o **default** em inglês do adapter — o comportamento de
hoje, intocado.

### Colunas do Monday

O Monday é **orientado a colunas**, e os **ids** das colunas de um board real raramente são os
ids-default (`status`/`tags`/`person`/`long_text`). Aponte os ids reais com:

| Env var | Coluna | Default |
| --- | --- | --- |
| `MONDAY_STATUS_COLUMN` | status | `status` |
| `MONDAY_LABELS_COLUMN` | tags/labels | `tags` |
| `MONDAY_PEOPLE_COLUMN` | pessoas (assignee) | `person` |
| `MONDAY_BODY_COLUMN` | long-text (corpo da issue) | `long_text` |

Cada uma é **opcional**: vazia = usa o default do adapter. Combine-as com o `MONDAY_STATUS_MAP` para
casar tanto a coluna certa quanto os rótulos dela. Também **vale no próximo restart**.

## 4. Como a troca se comporta

- A troca **persiste** no `app_config` e **vale no próximo restart** — ela **não** troca a origem
  em execução (o daemon instancia o backend no boot). O cockpit sinaliza "· exige restart".
- Selecionar um provedor **SaaS sem credencial** é **bloqueado** com `400` e uma dica nomeando as
  env vars que faltam (ex.: *"origem 'jira' sem credenciais configuradas — defina JIRA_BASE_URL,
  JIRA_EMAIL, JIRA_API_TOKEN e reinicie"*).
- Se o daemon subir com `ROBOTO_ISSUE_PROVIDER=<saas>` **sem** as credenciais, ele **falha-rápido no
  boot** (`ValueError` nomeando as env vars) em vez de cair calado no GitHub.

## 5. Segredos no banco (cifra opcional)

Por padrão, os tokens persistidos no `app_config` (GitHub, Telegram, OpenRouter, Jira/Monday/Trello,
Tavily, STT, `PROVIDER_ACCOUNTS`) ficam **em claro** no banco — o comportamento de sempre. Para
**cifrá-los em repouso** (RNF3), defina a chave-mestra `ROBOTO_SECRET_KEY` no ambiente:

- **Sem** `ROBOTO_SECRET_KEY` → nada muda (valores em claro, byte-idêntico a hoje). A cifra é
  **opt-in**.
- **Com** `ROBOTO_SECRET_KEY` → ao gravar, os **valores-segredo** são cifrados (prefixo `enc:v1:`);
  ao ler, são decifrados de volta para quem consome. Status maps, ids de coluna e flags **não** são
  segredo e seguem em claro.

### Gerar a chave

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Guarde o valor como `ROBOTO_SECRET_KEY` **apenas no ambiente** (ansible-vault em prod, `.env`/compose
em dev). A chave-mestra **nunca** entra no `app_config` nem no git — ela protege o banco, então não
pode viver dentro dele.

### Ligar é não-quebrante

Ligar a chave num banco existente é seguro: os **valores antigos em claro continuam legíveis** (a
leitura tolera o legado sem prefixo) e as **novas gravações passam a ser cifradas**. Não há migração
obrigatória. (Re-cifrar os valores legados é opcional e fica para uma rotina futura de rotação.)

> **Atenção:** quem tem a chave decifra tudo; quem **perde** a chave **não recupera** os valores já
> cifrados. Trate `ROBOTO_SECRET_KEY` como um segredo crítico, com backup fora do banco.
