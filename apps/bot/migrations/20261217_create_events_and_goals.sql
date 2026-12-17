-- Stage 4: shared catalogue of races/events and per-athlete goals.
-- Additive only: new tables, no change to existing ones. Safe to re-run.
BEGIN;

SELECT pg_advisory_xact_lock(20261217, 1);

CREATE TABLE IF NOT EXISTS sport_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 3 AND 200),
    name_search text NOT NULL,
    sports text[] NOT NULL CHECK (cardinality(sports) BETWEEN 1 AND 6),
    start_date date NOT NULL,
    end_date date,
    country text CHECK (country IS NULL OR country ~ '^[A-Z]{2}$'),
    region text,
    city text,
    lat double precision CHECK (lat IS NULL OR lat BETWEEN -90 AND 90),
    lon double precision CHECK (lon IS NULL OR lon BETWEEN -180 AND 180),
    courses jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(courses) = 'array'),
    website text CHECK (website IS NULL OR website ~* '^https?://'),
    source text NOT NULL CHECK (source IN ('user', 'intervals', 'open_data')),
    external_id text,
    visibility text NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'private')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date IS NULL OR end_date >= start_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS sport_events_source_external_key
    ON sport_events (source, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS sport_events_start_date_idx ON sport_events (start_date);
CREATE INDEX IF NOT EXISTS sport_events_created_by_idx ON sport_events (created_by);

CREATE TABLE IF NOT EXISTS athlete_goals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    event_id uuid NOT NULL REFERENCES sport_events (id) ON DELETE RESTRICT,
    course_name text,
    priority text NOT NULL DEFAULT 'A' CHECK (priority IN ('A', 'B', 'C')),
    target jsonb NOT NULL DEFAULT '{"kind": "finish"}'::jsonb CHECK (jsonb_typeof(target) = 'object'),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'done', 'cancelled')),
    notes text CHECK (notes IS NULL OR length(notes) <= 1000),
    -- intervals.icu calendar export: only written after explicit confirmation.
    intervals_export text NOT NULL DEFAULT 'none'
        CHECK (intervals_export IN ('none', 'pending', 'exported', 'failed')),
    intervals_event_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS athlete_goals_active_event_key
    ON athlete_goals (owner_id, event_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS athlete_goals_owner_idx ON athlete_goals (owner_id, status);

COMMIT;
