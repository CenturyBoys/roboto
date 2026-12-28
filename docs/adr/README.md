# ADRs — Architecture Decision Records

Registro das **decisões de arquitetura** do Potter: o *porquê* de uma escolha, não só o *como*. Um
ADR é curto, imutável depois de aceito (uma decisão nova o **supersede**, não o edita) e numerado em
sequência (`NNNN-titulo.md`).

Isto complementa as **trilhas** (`docs/trilha-*.md`, o *como funciona* vivo) e o **doc-in-sync**
(AGENTS §5): uma mudança de domínio observável que embute uma decisão registra o *porquê* aqui.

Formato (leve, adaptado ao repo):

- **Status** — proposto / aceito / supersedido por #N
- **Contexto** — o problema/incidente que forçou a decisão
- **Decisão** — o que foi decidido (valores, defaults, regras)
- **Consequências** — o que passa a valer, trade-offs, o que fica fora

| ADR | Título |
|---|---|
| [0001](0001-higiene-de-ambiente.md) | Higiene de ambiente da frota (limiares + allowlist + segurança multi-projeto) |
| [0002](0002-release-versionamento-auto-update.md) | Release, versionamento e auto-update da frota (SemVer + changeset + GHCR + self-update com gate humano) |
