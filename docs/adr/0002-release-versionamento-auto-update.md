# ADR-0002 — Release, versionamento e auto-update da frota

- **Status:** proposto
- **Épico / Issues:** épico "Release, versionamento e auto-update da frota" + filhas (changeset gate,
  `release.yml`+GHCR, `release-manifest.yml`, tick de self-update + cockpit, updater-sidecar)
- **Código:** a implementar pelas filhas — `.github/workflows/release.yml`, `changes/`, `pyproject.toml`
  (versão), `src/roboto/app/` (tick de self-update + proposta no cockpit), `docker/` (updater-sidecar)

## Contexto — o incidente silencioso

Hoje não existe de onde uma instância da frota "se atualizar". Diagnóstico do estado atual:

- `pyproject.toml :: version = "0.0.1"` é **estático** e o repo tem **zero tags e zero releases**.
- O CI (`ci.yml`) só roda Tier-1 (ruff / mypy / pytest / evals + build do front). Ele **não builda
  nem publica imagem** em registry nenhum.
- As instâncias que rodam de verdade sobem de **imagem buildada na máquina local**
  (`docker-compose.dogfood.yml` usa `continuous_development-app:latest`, que só existe no host). Não
  há artefato versionado para uma instância puxar.

Consequência operacional: "atualizar" = ir na máquina, `git pull` + `docker compose build`. Sem
transição controlada, sem rollback, sem changelog, sem saber qual versão roda onde. O operador se
pega **desatualizado** porque não há um canal de release que a instância observe.

A decisão: estabelecer um pipeline de release **determinístico e auditado** (a imagem Docker vira um
release artifact do GitHub), uma transição de versão **robusta** (expand/contract + rollback) e um
auto-update que **nunca** age sem gate humano — coerente com "merge sempre humano" (D7) e
"determinismo primeiro".

## Decisão

### 1. Versão = SemVer, fonte única

`pyproject.toml :: version` é a verdade (SemVer `MAJOR.MINOR.PATCH`), exposta em runtime via
`importlib.metadata.version("roboto")` para a instância saber a própria versão e comparar com a
Releases API. A tag `vX.Y.Z` do git e essa versão andam juntas.

### 2. Changelog = fragmento YAML por PR (changeset-style)

- Cada PR deposita um fragmento `changes/<pr>-<slug>.yml` com `{ type, bump, note, breaking }`.
- Um **gate de CI** (Tier-1, no mesmo espírito do `evals_gate.py`) **barra o merge** se não houver
  fragmento — exceto com a label `no-changelog`.
- Cortar a release é um workflow disparado por **humano**: lê os fragmentos, calcula o `bump` (o
  maior entre eles), escreve `CHANGELOG.md`, bumpa `pyproject`, limpa `changes/`, commita e **cria a
  tag `vX.Y.Z`**. Mantém o humano no laço também no corte da versão.

### 3. Publicação = a tag dispara `release.yml`

- Builda o `Dockerfile` (já multi-stage e completo) e faz **push para o GHCR por digest**:
  `ghcr.io/centuryboys/roboto:X.Y.Z`, `:X.Y` e o ponteiro de canal `:stable`.
- Cria o **GitHub Release** com os artifacts (o "github artifacts" pedido):
  - `release-manifest.yml` — o coração do auto-update (ver item 4);
  - o `CHANGELOG` consolidado do release; (opcional) SBOM.

### 4. Artifacts = imagem no GHCR + `release-manifest.yml`

A **imagem Docker é um release artifact**, hospedada no GHCR (GitHub Packages) e referenciada **por
digest** (não por tag mutável) no manifesto. O `release-manifest.yml` descreve a release para o
auto-updater consumir de forma determinística:

| Campo | Para quê |
|---|---|
| `version` | SemVer desta release. |
| `image_digest` | digest imutável da imagem no GHCR (o que a instância puxa). |
| `previous` | versão anterior (alvo de rollback). |
| `min_compatible` | menor versão que pode pular direto para esta (decide pulo vs. degrau-a-degrau). |
| `migrations` | faixa de migrations desta release (ex.: `0007→0009`). |
| `breaking` | há mudança incompatível? (destaca no cockpit antes do aceite). |
| `rollback_safe` | o rollback para `previous` é seguro contra o schema migrado? |

### 5. Auto-update = self-update de dentro, SEMPRE com aprovação humana

Decisão explícita do dono: **nenhuma instância sobe release nova sem clique** — nem a dogfood. Fluxo:

1. Um **tick** no roboto consulta a Releases API do canal da instância → achou versão nova compatível
   → **posta uma proposta no cockpit** (versão, changelog, `breaking`, faixa de migration). Não sobe
   nada sozinho.
2. Humano aprova no cockpit → o roboto **drena** (para de reivindicar run novo e deixa o WIP terminar,
   reusando a lógica de claim/WIP que já existe).
3. O swap do container **não** é feito pelo próprio roboto (um container não se recria limpo — o
   processo que orquestra morreria no meio). O roboto sobe um **updater-sidecar efêmero** via
   `docker.sock` (as instâncias já montam `/var/run/docker.sock`). O sidecar: `pull` por digest →
   recria o roboto com os mesmos volumes/env → espera `/healthz` → **rollback para o digest anterior
   se o health gate falhar**.

Isto casa com o harness determinístico (a frota se opera via `docker.sock`, sem agente externo no
host) e com a filosofia "output do modelo = proposta; política determinística decide".

### 6. Transição robusta = expand/contract

As migrations já são forward-only, aplicadas no boot. Para o rollback do item 5 funcionar, a regra de
ouro é **só mudança aditiva por release** — imagem N e N+1 convivem no mesmo schema durante o swap
(expand/contract). Mudança destrutiva (ex.: drop de coluna) se parte em **duas** releases. Uma release
que viole isso marca `rollback_safe: false` no manifesto, e o cockpit avisa que não há volta fácil
**antes** do aceite humano.

### 7. Canais e a migração do dogfood

Canais `stable` / `beta` / `dogfood` (ponteiros de tag no GHCR + filtro na Releases API). O
`docker-compose.dogfood.yml` migra de `continuous_development-app:latest` (imagem local) para uma tag
do GHCR — é o **primeiro beneficiário** e a cobaia natural do fluxo, mas **ainda com aprovação
humana** (item 5 vale para todas as instâncias).

## Consequências

- A frota passa a ter um canal de release observável: a instância **vê** quando há versão nova e
  **propõe** a atualização, fechando o laço do "me pego desatualizado".
- Trade-off aceito: aprovação humana em **toda** instância (mais fricção, máximo controle) — preferido
  à autonomia total, coerente com "merge sempre humano" (D7) e com proteger o seat da assinatura.
- A imagem no GHCR tende a **privada** → cada instância precisa de um token de pull (mais um segredo
  no env). Pública simplificaria o auto-update; a escolha fica para a issue de `release.yml`.
- Expand/contract exige **disciplina de migration** (aditivo por release; destrutivo em duas) — o
  preço de ter rollback barato e swap sem downtime.
- Instância muito velha → última usa `min_compatible` para decidir pulo direto vs. subir degrau a
  degrau; sem isso, o pulo poderia atravessar uma migration incompatível.
- Docker/registry ausentes degradam para no-op (a proposta não aparece), nunca derrubam o daemon.
