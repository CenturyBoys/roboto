# Changelog

Releases notáveis — formato derivado de `changes/`.

## [0.1.0] - 2026-12-28

### Adicionado
- changeset gate — todo PR exige um fragmento de changelog em `changes/*.yml`; consolidação determinística gera CHANGELOG + bump SemVer no corte da release (ADR-0002)
- pipeline de release — a tag `vX.Y.Z` builda e publica a imagem do fleet no GHCR (privada) por digest, com as tags X.Y.Z/X.Y/stable; expõe o digest p/ o manifesto (ADR-0002)
- release-manifest.yml anexado ao GitHub Release — descreve versão/digest/previous/min_compatible/migrations/breaking/rollback_safe p/ o auto-updater consumir; rollback_safe derivado de breaking + detecção de SQL destrutivo (ADR-0002)
- auto-update — tick periódico detecta release nova no canal e PROPÕE no cockpit (nunca aplica sozinho); painel "Atualização do sistema" com aprovação humana, seleção de canal e token de pull do GHCR editável; versão exposta no GET /env (ADR-0002)
- updater-sidecar — ao aprovar, a instância drena o WIP e lança um sidecar efêmero via docker.sock que faz pull por digest, recria o container, valida o /healthz e faz rollback para o digest anterior se falhar (honra rollback_safe/expand-contract) (ADR-0002)
