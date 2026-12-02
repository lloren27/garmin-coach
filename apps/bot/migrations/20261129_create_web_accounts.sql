CREATE TABLE IF NOT EXISTS web_accounts (
    id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    email text NOT NULL UNIQUE,
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    disabled_at timestamptz
);
CREATE TABLE IF NOT EXISTS web_sessions (
    id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES web_accounts(id),
    token_hash text NOT NULL UNIQUE,
    csrf_secret text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS web_sessions_account_id_idx ON web_sessions (account_id);
CREATE TABLE IF NOT EXISTS web_login_attempts (
    account_id uuid NOT NULL REFERENCES web_accounts(id),
    ip_address text NOT NULL,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    retry_after timestamptz,
    PRIMARY KEY (account_id, ip_address)
);
CREATE TABLE IF NOT EXISTS web_login_ip_attempts (
    ip_address text PRIMARY KEY,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    retry_after timestamptz
);
