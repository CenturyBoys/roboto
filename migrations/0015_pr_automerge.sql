-- 0015_pr_automerge — auto-merge resiliente (#370): a review do fleet aprova o PR e o laço de
-- auto-merge mergeia quando ficar `mergeable=CLEAN`, re-tentando em vez de desistir no 1º 405
-- (CI ainda pendente no review). `approved` = review aprovou este sha; `merge_tries` = tentativas
-- de merge que falharam, p/ ESCALAR após N em vez de encalhar mudo. Idempotente (IF NOT EXISTS).

ALTER TABLE pr_review_state ADD COLUMN IF NOT EXISTS approved    BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE pr_review_state ADD COLUMN IF NOT EXISTS merge_tries INT     NOT NULL DEFAULT 0;
