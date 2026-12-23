# ADR-0001 — Higiene de ambiente da frota

- **Status:** aceito
- **Issues:** #466 (esta decisão), #469 / #470 / #471 (operações), #472 (agente periódico)
- **Código:** `src/roboto/app/hygiene.py` (operações), `src/roboto/app/loops.py`
  (`process_hygiene_tick`), `src/roboto/runtime.py` (agendamento), `src/roboto/config.py` (limiares)

## Contexto — o incidente

O disco da máquina da frota chegou a **92% de uso** e **matou a CI**: ao subir o Postgres efêmero do
`service_provision` o Docker falhou com `No space left on device`. A causa foi acúmulo silencioso,
sem nenhuma visibilidade nem limpeza automática:

- **build cache do Docker** (~72 GB) de builds sucessivas dos repos-alvo;
- **imagens dangling** (~134, `<none>`) de rebuilds;
- **522 volumes efêmeros ANÔNIMOS** que os containers `roboto-run*` (postgres/redis do CI por-run)
  criam por default e que nunca eram removidos.

A limpeza manual liberou ~90 GB. A decisão: automatizar a higiene de forma **segura, determinística
e auditada** — e dar **visibilidade** (o Monitor mostra a máquina chegando no limite, #467/#468).

## Decisão

### 1. Tudo é DETERMINÍSTICO (limiar) e AUDITADO — nunca LLM

A higiene é disparada por **limiar de disco**, não por julgamento de modelo. O agente periódico
(`process_hygiene_tick`, a cada `ROBOTO_HYGIENE_INTERVAL_S`, default **1800 s**) lê o disco; abaixo
do limiar é **no-op barato** (uma leitura). Toda limpeza emite um `CleanupReport` serializável
(operação / removidos / GB liberados / pulados / erros) e o tick persiste a **última limpeza**
(`HYGIENE_LAST_RUN` no `app_config`: `{at, freed_gb, summary}`), exposta em `GET /env` → Monitor.

### 2. Os quatro limiares e seus defaults (o *porquê* dos valores)

Configuráveis via `config.py` / env; os defaults vêm deste ADR:

| Limiar | Env | Default | Porquê |
|---|---|---|---|
| GC por uso de disco | `ROBOTO_DISK_GC_PCT` | **85%** | folga confortável abaixo dos 92% que quebraram a CI — roda o GC **antes** de apertar, com margem para o GC surtir efeito. |
| Abort pré-CI | `ROBOTO_DISK_ABORT_PCT` | **92%** | é o ponto exato do incidente: se **após** o GC o disco ainda está aqui, não há espaço para subir serviços — a guarda ABORTA a CI com mensagem clara em vez do `No space left` mudo. |
| Teto do build cache | `ROBOTO_BUILD_CACHE_CAP_GB` | **20 GB** | mantém o cache **quente** das builds recentes (acelera o CI) e poda só o excedente — não zera o cache (senão toda build vira fria). O incidente tinha ~72 GB. |
| Idade de worktree | `ROBOTO_WORKTREE_MAX_AGE_DAYS` | **7 dias** | worktree/clone efêmero sem uso há mais de uma semana quase certamente é lixo; abaixo disso pode ser trabalho em curso — conservador para não apagar árvore com trabalho não-empurrado. |

### 3. ALLOWLIST — recursos DURÁVEIS da frota NUNCA são podados

Volumes com sufixo durável são invariante-protegida (`is_protected`): `*_work`, `*_pgdata`,
`*_bot_claude`, `*_engine_conv`, `*_vscode`. São o estado persistente da frota (workspace,
banco, credenciais do bot, conversa do motor, VS Code). Cinto-e-suspensório para qualquer caminho
futuro que cogite remoção **nomeada** de volume.

### 4. O que É podável

- **build cache** do Docker acima do teto (`builder prune --keep-storage`);
- **imagens dangling** (`<none>`, sem tag e sem container) — reconstruíveis;
- **containers efêmeros `roboto-run*` PARADOS** (`rm -fv`), que levam junto o volume anônimo do CI;
- **worktrees `run-<id>`** sob `/work/.worktrees` sem uso há mais que o limite de idade.

### 5. SEGURANÇA — nunca tocar volume de outro projeto (máquina COMPARTILHADA)

Regra inegociável: o fleet só mexe no que é **dele**. Os 522 volumes órfãos do incidente eram
**anônimos** (hash) e, uma vez órfãos, **não dá para atribuí-los a um projeto** — uma varredura
`docker volume prune --dangling` cega apagaria volumes de **outros projetos** (perda de dado de
terceiros). Por isso **NÃO há varredura machine-wide de volumes**. A cura é na FONTE: o `-v` do
`docker rm -fv` descarta o volume anônimo **junto do container efêmero do fleet** — toca só o dele,
nunca o de terceiro; e o `service_provision` já usa `rm -fv` para não acumular em primeiro lugar.
Containers RODANDO, imagens EM USO e worktree/clone ATIVO (run vivo) nunca são tocados; em dúvida,
PULA e loga.

### 6. Configuração ao vivo via cockpit (aba Comportamento, #472)

Os quatro limiares são editáveis **sem reiniciar o daemon** pela aba **Comportamento** do cockpit
(`HygieneControl`). O backend expõe `GET /hygiene` (lê `os.environ`) e `PUT /hygiene` (persiste em
`app_config` + aplica ao `os.environ`) — o próximo tick periódico já usa o novo valor. Os campos e
seus intervalos válidos:

| Campo no PUT | Env | Mínimo |
|---|---|---|
| `disk_gc_pct` | `ROBOTO_DISK_GC_PCT` | 50–99 % |
| `build_cache_cap_gb` | `ROBOTO_BUILD_CACHE_CAP_GB` | ≥ 1 GB |
| `worktree_max_age_days` | `ROBOTO_WORKTREE_MAX_AGE_DAYS` | ≥ 1 dia |
| `hygiene_interval_s` | `ROBOTO_HYGIENE_INTERVAL_S` | ≥ 60 s |

> O intervalo do `run_periodic` é fixado no boot; alterar `hygiene_interval_s` em runtime aplica a
> partir do próximo reinício. Os demais (limiares e tetos) valem imediatamente.

## Consequências

- A frota se auto-limpa por limiar antes de estourar o disco, sem intervenção humana e sem risco a
  dados de outros projetos na mesma máquina.
- O Monitor mostra a última limpeza ("🧹 Última limpeza: há 12 min · liberou 3.4 GB"), fechando o
  laço de visibilidade (#467/#468).
- Os limiares são ajustáveis ao vivo pelo cockpit (aba Comportamento) sem restart (#472).
- Trade-off aceito: o build cache é mantido sob teto (algumas builds podem ficar frias após uma
  poda) e o reaper é conservador (lixo muito recente sobrevive) — preferimos segurança a agressão.
- Docker/disco ausentes degradam para no-op (log), nunca derrubam o daemon.
