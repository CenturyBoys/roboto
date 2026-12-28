# changes/ — fragmentos de changelog (changeset-style)

Todo PR deposita **um fragmento** aqui descrevendo a mudança human-facing. No corte da release eles
são consolidados — de forma determinística, sem LLM — num bloco de `CHANGELOG.md` + um bump SemVer da
versão. Decisão: **ADR-0002** (`docs/adr/0002-release-versionamento-auto-update.md`).

## Formato

Um arquivo `changes/<slug>.yml` (ex.: `498-changeset-gate.yml`):

```yaml
type: feat          # tipo Conventional Commit: feat/fix/docs/refactor/chore/test/ci/perf/build/style/revert
bump: minor         # patch | minor | major (o bump da release = o MAIOR entre os fragmentos)
note: nota curta    # frase human-facing em pt-BR — é o que vai literalmente pro CHANGELOG
breaking: false     # opcional; true força bump major e marca ⚠️ no CHANGELOG
```

## Gate

`scripts/changeset_gate.py` (workflow `changeset-gate`) deixa o CI **vermelho** se o PR não adiciona
nenhum `changes/*.yml`. Escape: `[skip-changelog]` no título do PR (ex.: revert de merge, corte de
release). O gate também valida o formato de todos os fragmentos presentes.

## Corte da release

`python scripts/changeset_release.py` (disparado por humano) consolida tudo, bumpa `pyproject.toml` +
`src/roboto/__init__.py`, limpa esta pasta e imprime a tag `vX.Y.Z` a criar — que dispara o
`release.yml` (issue #499).
