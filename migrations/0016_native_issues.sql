-- 0016_native_issues — backend NATIVO de issues (Trilha P, P2 #448; research/P-provedores-de-issue.md §6).
-- A issue deixa de SER o GitHub: aqui o Postgres é a FONTE DA VERDADE operacional das issues nativas
-- (`native:<repo>#<n>`), e o espelho em markdown no repo (`.roboto/issues/NNNN.md`) é write-through
-- durável/auditável — best-effort, NUNCA barra a verdade do pg (§8.3). `tenant` em toda tabela (D17).
--
-- `number` é serial POR (tenant, repo): o Postgres não tem serial por-grupo, então usamos um contador
-- transacional `issue_seq(tenant, repo, next)` — o INSERT da issue incrementa o contador DENTRO da
-- mesma transação (UPSERT com `next = issue_seq.next + 1` + `RETURNING`), serializado pelo lock de
-- linha do próprio UPSERT. Escolhido por ser o mais simples e correto (sem advisory lock nem race no
-- max()+1). Idempotente (IF NOT EXISTS) — re-rodar é no-op.

CREATE TABLE IF NOT EXISTS issue_seq (
    tenant TEXT NOT NULL,
    repo   TEXT NOT NULL,
    next   INT  NOT NULL DEFAULT 1,
    PRIMARY KEY (tenant, repo)
);

CREATE TABLE IF NOT EXISTS issue (
    tenant     TEXT        NOT NULL,
    repo       TEXT        NOT NULL,
    number     INT         NOT NULL,
    title      TEXT        NOT NULL DEFAULT '',
    body       TEXT        NOT NULL DEFAULT '',
    state      TEXT        NOT NULL DEFAULT 'open',      -- open | closed
    status     TEXT        NOT NULL DEFAULT 'backlog',   -- StatusCanonico (backlog, to-do, ...)
    url        TEXT        NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant, repo, number)
);
CREATE INDEX IF NOT EXISTS issue_open_idx ON issue (tenant, repo, state);

CREATE TABLE IF NOT EXISTS issue_label (
    tenant TEXT NOT NULL,
    repo   TEXT NOT NULL,
    number INT  NOT NULL,
    label  TEXT NOT NULL,
    PRIMARY KEY (tenant, repo, number, label)
);

-- grafo NATIVO de ligação entre issues (fonte DIRETA de `native_issue_links` — sem parsear corpo).
-- kind ∈ depends_on | child_of | epic (mesmo vocabulário de app/issue_graph).
CREATE TABLE IF NOT EXISTS issue_edge (
    tenant TEXT NOT NULL,
    repo   TEXT NOT NULL,
    source INT  NOT NULL,
    target INT  NOT NULL,
    kind   TEXT NOT NULL,
    PRIMARY KEY (tenant, repo, source, target, kind)
);
CREATE INDEX IF NOT EXISTS issue_edge_src_idx ON issue_edge (tenant, repo, source);

CREATE TABLE IF NOT EXISTS issue_comment (
    id         BIGINT      PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    tenant     TEXT        NOT NULL,
    repo       TEXT        NOT NULL,
    number     INT         NOT NULL,
    author     TEXT        NOT NULL DEFAULT '',
    body       TEXT        NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS issue_comment_issue_idx ON issue_comment (tenant, repo, number, id);

-- assignees da issue (o fleet 'levanta a mão' ao assumir — #150).
CREATE TABLE IF NOT EXISTS issue_assignee (
    tenant TEXT NOT NULL,
    repo   TEXT NOT NULL,
    number INT  NOT NULL,
    login  TEXT NOT NULL,
    PRIMARY KEY (tenant, repo, number, login)
);
