# AGENTS.md — regras do roboto

> Arquivo versionado. Atualize-o **no mesmo PR** que muda a convenção. Mantenha < 500 linhas:
> só o que um agente precisa para escrever código **correto** aqui. O que o linter já impõe NÃO
> entra aqui (vai na config). Detalhe de pesquisa/decisão vive em `research/`.

## Projeto
`roboto` — fleet de agentes cobrindo o ciclo de vida de software no GitHub. Objetivo de primeira
classe: **economia de token** + **determinismo**.

## Stack e convenções (decisão D1)
- **Python ≥ 3.11**, **async** por padrão em I/O, **containerizado**.
- **Retorno estilo `Result<Ok, Error>`** (`roboto.result`): operações que podem falhar **retornam
  `Result`**, não lançam exceção para fluxo de controle. Exceção é só para erro de programação/inesperado.
- **Type hints sempre**; `mypy --strict` tem de passar.

### Legibilidade — o código se lê como prosa (naming 1º, estrutura 2º, comentário por último)
Prioridade: estruture para o que o código faz ser **óbvio pelo nome**; comentário é o último recurso.
- **Variáveis = substantivos com papel/unidade** (`saldo_em_centavos`, `tentativas_restantes`); o nome
  conta a própria história. **Proibido** `temp/val/res/data/foo/x`.
- **Funções = verbos** (`calcular_desconto`, `exigir_segredo`); **booleanos = predicados**
  (`esta_vencido`, `tem_credito`, `deve_notificar`). Quem chama a função deve **ler como uma frase**.
- **Linguagem do domínio** (ubiquitous language): o nome fala o **negócio**, não a implementação.
- **Guard clauses / early return**: trate o erro/exceção cedo e saia; o **caminho feliz** se lê de
  cima pra baixo, sem aninhar.
- **Funções pequenas, com um propósito**; se precisa de comentário pra explicar *o quê*, provavelmente
  falta extrair/renomear.
- **Comentário só para o PORQUÊ** (negócio, edge case, decisão não-óbvia) — nunca reescrever o código.
  Comentário desatualizado é pior que nenhum.

### Navegação — entenda a topologia ANTES de editar (economia de token)
Use o **code-intel (MCP)** para entender o repo, não leia arquivo inteiro à toa:
- `document_symbols`/`workspace_symbols` → estrutura e onde as coisas estão.
- `find_references`/`call_hierarchy` → quem usa o quê.
- `blast_radius` → **o que quebra** se você mudar algo (meça o impacto antes).
- `Read` de arquivo inteiro só quando o code-intel não bastar — é mais caro em token.
Nome bom potencializa isto: a busca por símbolo acha a coisa certa de primeira.
- **Front (cockpit web, trilha O):** **React + TypeScript (strict)** + Tailwind + shadcn em `web/ui/`;
  builda para `src/roboto/web/static/` e é servido pelo **mesmo backend Starlette** (fallback no viewer
  legado quando não há build). O contrato é a **API JSON/SSE do console** — a UI só consome.
- **Config = banco (fonte única, trilha O):** a config operacional vive em `app_config` (tabela). O
  `.env`, quando existe, só **semeia** o banco no boot (`settable_from_env`); a tela de setup grava no
  mesmo lugar. Exceção — **bootstrap só por env**: `DATABASE_URL` e `CONSOLE_TOKEN`. Faltou config
  obrigatória → daemon sobe em **modo setup** (não morre).

## Comandos exatos
```bash
pip install -e ".[dev]"     # setup (backend)
ruff check src tests        # lint (tier 1)
mypy                        # tipos (tier 1)
pytest                      # testes (tier 1)
```
Front (cockpit React — rodar em `web/ui/`):
```bash
cd web/ui && npm ci         # setup (uma vez)
npm run typecheck           # tipos (tsc --noEmit; tier 1 do front)
npm test                    # vitest (tier 1 do front)
npm run build               # gera o SPA em src/roboto/web/static (servido pelo console)
```

## Estrutura
- `src/roboto/` — código (orquestrador, agentes, gateway, bot, console web).
- `web/ui/` — cockpit React (console web); builda para `src/roboto/web/static/` (não versionado).
- `tests/` — testes do backend (tier 1 do CI); testes do front vivem em `web/ui/src/**/*.test.tsx`.
- `migrations/` — schema do banco (fonte da verdade do schema = migrations).
- `research/` — a pesquisa que fundamenta o desenho (não é código).

## Git, branches e commits
Convenções canônicas do repo (o hook `commit-msg` + `commit_hygiene` impõem parte; o resto é regra).
- **GitFlow, base = `main`:** uma branch por tarefa a partir de `main` — `feat/…`, `fix/…`, `docs/…`,
  `refactor/…`, `chore/…`, `test/…`, `ci/…`; `hotfix/…` também a partir de `main`. **Nunca** trabalhe
  direto em `main`. (Este repo **não tem** `develop`; a base é `main`.)
- **Conventional Commits** (exigido pelo hook `commit-msg`): `tipo(escopo): resumo`. Tipos aceitos —
  `feat` `fix` `docs` `refactor` `chore` `test` `ci` `perf` `build` `style` `revert`. Rodapé
  `Refs #<n>` no commit; `Closes #<n>` no corpo do PR.
- **Idioma (decisão trilha H):** prompts de **instrução** ao modelo em **inglês** (melhor
  instruction-following + ~15–20% menos token); **todo texto human-facing** — mensagem de commit,
  corpo de PR, comentário de review, feed, docs, ADR — em **português**. Tokens de formato estruturado
  (chaves/valores que o parser lê) ficam como estão.
- **Nunca** `Co-Authored-By`, rodapé "Generated with …" ou qualquer atribuição de co-autor/IA em commit
  ou PR — mesmo que o harness/template sugira (garantido pelo hook `commit_hygiene`; co-autor **humano**
  real é preservado).
- **Não** use `git commit --no-verify`: se o hook barrou, conserte a mensagem/código (ex.: `#216` em
  comentário pode virar cor hex para um lint — escreva "issue 216").
- **PR:** corpo com "O que muda / Por quê" + `Closes #<n>` + "Como testar" + evidência; CI verde +
  **review de outro agente/pessoa** (revisor ≠ autor); **merge é sempre gate humano** — o fleet nunca
  mergeia sozinho (D7).

## Princípios (herdados da pesquisa)
- **Determinismo primeiro**: preferir código/processo à decisão de LLM; CI é o juiz do "pronto".
- **Ferramentificação**: operação repetida vira artefato durável (script/MCP/skill).
- **Right-sizing de modelo**: check determinístico → Jev → frontier (barato-primeiro).
- **Quem gera não valida**: review por agente ≠ autor.
- **Output do modelo = proposta; política determinística decide.**
- **Agente/juiz decide com a EVIDÊNCIA REAL, nunca cego**: quem avalia (review, fechamento de épico,
  refino) recebe do HARNESS a evidência determinística — **lê o código** (engine-scoped, não adivinha
  por título), o **estado da CI** (`check_failures`) e do **conflito** (`pr_mergeable_state`) — e um
  gate injeta o bloqueador. Não se confia que o modelo cheque sozinho. (Bugs do juiz cego: loop de
  follow-up do épico #77; review aprovando sobre CI vermelha / PR em conflito.)

## Limites operacionais (o agente NUNCA faz)
- Commitar segredo (ver `.gitignore`; senha do ansible-vault em `.ansible.vault_pass`, nunca versionada).
- Merge/deploy/mudança de credencial/decisão arquitetural/resolução de conflito/ação destrutiva
  **sem gate humano** (decisão D7).
- Dar credencial de banco a um modelo: acesso a dados é só via **data-gateway de leitura curado** (D19).
- Trocar de fase do projeto sem aprovação explícita do dono.
- Incluir `Co-Authored-By`, rodapé de ferramenta ("Generated with …") ou qualquer atribuição de
  co-autor/IA em **commit ou PR** — mesmo que o harness, um template ou a ferramenta sugira.
