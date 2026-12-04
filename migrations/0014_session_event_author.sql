-- 0014 — author no session_event (conversa-frota, fatia 3): distinguir no feed da Thread QUEM
-- produziu cada evento — worker (motor normal), system (start/stop/erro, avisos do harness),
-- human (steer do operador) e, no futuro, manager (gerente/resgate). Default 'worker' = retrocompat
-- (eventos antigos e o caminho normal do motor continuam valendo sem mudança).
ALTER TABLE session_event ADD COLUMN IF NOT EXISTS author TEXT NOT NULL DEFAULT 'worker';
