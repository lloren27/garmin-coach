CREATE TABLE IF NOT EXISTS activities (
    id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    activity_date date NOT NULL,
    started_at_utc timestamptz,
    sport text NOT NULL,
    document jsonb NOT NULL,
    last_seen_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, id)
);
CREATE INDEX IF NOT EXISTS activities_owner_date_idx
    ON activities (owner_id, activity_date DESC, started_at_utc DESC);

CREATE TABLE IF NOT EXISTS activity_source_records (
    owner_id text NOT NULL,
    source text NOT NULL,
    source_activity_id text NOT NULL,
    activity_id uuid NOT NULL,
    PRIMARY KEY (owner_id, source, source_activity_id),
    FOREIGN KEY (owner_id, activity_id) REFERENCES activities(owner_id, id)
);
CREATE INDEX IF NOT EXISTS activity_source_records_activity_idx
    ON activity_source_records (owner_id, activity_id);

CREATE TABLE IF NOT EXISTS activity_conflicts (
    id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    fingerprint text NOT NULL,
    activity_ids uuid[] NOT NULL,
    source_records jsonb NOT NULL,
    detected_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, fingerprint)
);
