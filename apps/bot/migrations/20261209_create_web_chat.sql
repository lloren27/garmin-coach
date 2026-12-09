ALTER TABLE coach_ai_jobs
    ADD COLUMN IF NOT EXISTS expires_at timestamptz;

ALTER TABLE coach_ai_jobs
    ADD COLUMN IF NOT EXISTS web_account_id uuid
    REFERENCES web_accounts(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS coach_ai_jobs_web_account_updated_idx
    ON coach_ai_jobs (web_account_id, updated_at)
    WHERE delivery_channel = 'web';

CREATE INDEX IF NOT EXISTS coach_ai_jobs_web_owner_active_idx
    ON coach_ai_jobs ((document->>'owner_id'), expires_at)
    WHERE delivery_channel = 'web' AND status IN ('pending', 'running');

CREATE INDEX IF NOT EXISTS coach_ai_jobs_web_expiration_idx
    ON coach_ai_jobs (expires_at)
    WHERE delivery_channel = 'web' AND status IN ('pending', 'running');

CREATE TABLE IF NOT EXISTS web_chat_idempotency (
    account_id uuid NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE,
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 200),
    request_hash text NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    job_id text NOT NULL UNIQUE REFERENCES coach_ai_jobs(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, idempotency_key)
);