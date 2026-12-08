CREATE TABLE IF NOT EXISTS telegram_account_links (
    id uuid PRIMARY KEY,
    telegram_user_id text NOT NULL CHECK (btrim(telegram_user_id) <> ''),
    account_id uuid NOT NULL REFERENCES web_accounts(id),
    linked_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

CREATE UNIQUE INDEX IF NOT EXISTS telegram_account_links_active_user_idx
    ON telegram_account_links (telegram_user_id) WHERE revoked_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS telegram_account_links_active_account_idx
    ON telegram_account_links (account_id) WHERE revoked_at IS NULL;
