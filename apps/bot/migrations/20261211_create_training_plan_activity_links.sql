BEGIN;

SELECT pg_advisory_xact_lock(20261211, 1);
LOCK TABLE training_plans, planned_sessions, activities IN SHARE MODE;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'training_plans'::regclass
          AND conname = 'training_plans_owner_id_id_key'
    ) THEN
        ALTER TABLE training_plans
            ADD CONSTRAINT training_plans_owner_id_id_key UNIQUE (owner_id, id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'planned_sessions'::regclass
          AND conname = 'planned_sessions_owner_id_id_key'
    ) THEN
        ALTER TABLE planned_sessions
            ADD CONSTRAINT planned_sessions_owner_id_id_key UNIQUE (owner_id, id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'planned_sessions'::regclass
          AND conname = 'planned_sessions_owner_plan_id_id_key'
    ) THEN
        ALTER TABLE planned_sessions
            ADD CONSTRAINT planned_sessions_owner_plan_id_id_key
            UNIQUE (owner_id, training_plan_id, id);
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS training_plan_revisions (
    plan_id text NOT NULL,
    owner_id text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    snapshot jsonb NOT NULL,
    actor_id text NOT NULL,
    change_summary text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, revision),
    FOREIGN KEY (owner_id, plan_id)
        REFERENCES training_plans (owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS planned_session_activities (
    owner_id text NOT NULL,
    session_id text NOT NULL,
    activity_id uuid NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, activity_id),
    UNIQUE (owner_id, activity_id),
    UNIQUE (session_id, position),
    FOREIGN KEY (owner_id, session_id)
        REFERENCES planned_sessions (owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, activity_id)
        REFERENCES activities (owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS training_plan_activity_audit (
    id text PRIMARY KEY,
    owner_id text NOT NULL,
    plan_id text NOT NULL,
    session_id text NOT NULL,
    activity_id uuid,
    actor_id text NOT NULL,
    action text NOT NULL CHECK (
        action IN ('linked', 'unlinked', 'result_changed', 'legacy_import')
    ),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id, plan_id)
        REFERENCES training_plans (owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, plan_id, session_id)
        REFERENCES planned_sessions (owner_id, training_plan_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, activity_id)
        REFERENCES activities (owner_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS planned_session_activities_owner_session_position_idx
    ON planned_session_activities (owner_id, session_id, position);
CREATE INDEX IF NOT EXISTS training_plan_activity_audit_owner_plan_created_idx
    ON training_plan_activity_audit (owner_id, plan_id, created_at);

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM planned_sessions
        WHERE NULLIF(BTRIM(completed_activity_id, E' \t\n\r\f'), '') IS NOT NULL
          AND BTRIM(completed_activity_id, E' \t\n\r\f') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
          AND BTRIM(completed_activity_id, E' \t\n\r\f') !~* '^activity:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    ) THEN
        RAISE EXCEPTION 'legacy completed_activity_id has invalid format'
            USING ERRCODE = '23514';
    END IF;
END
$$;

CREATE TEMP TABLE stage2a_legacy_activity_import ON COMMIT DROP AS
SELECT
    p.id AS plan_id,
    p.owner_id,
    p.revision,
    ps.owner_id AS session_owner_id,
    ps.id AS session_id,
    BTRIM(ps.completed_activity_id) AS legacy_value,
    CASE
        WHEN BTRIM(ps.completed_activity_id, E' \t\n\r\f') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN BTRIM(ps.completed_activity_id, E' \t\n\r\f')
        ELSE SUBSTRING(BTRIM(ps.completed_activity_id, E' \t\n\r\f') FROM 10)
    END::uuid AS activity_id,
    ps.sport AS session_sport
FROM planned_sessions ps
JOIN training_plans p ON p.id = ps.training_plan_id
WHERE NULLIF(BTRIM(ps.completed_activity_id, E' \t\n\r\f'), '') IS NOT NULL;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM stage2a_legacy_activity_import
        WHERE owner_id <> session_owner_id
    ) THEN
        RAISE EXCEPTION 'legacy activity owner does not match its plan and session'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        WHERE NOT EXISTS (
            SELECT 1 FROM activities a
            WHERE a.owner_id = l.owner_id AND a.id = l.activity_id
        )
    ) THEN
        RAISE EXCEPTION 'legacy completed_activity_id references a missing or foreign activity'
            USING ERRCODE = '23503';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        JOIN activities a ON a.owner_id = l.owner_id AND a.id = l.activity_id
        WHERE LOWER(BTRIM(a.sport)) <> LOWER(BTRIM(l.session_sport))
    ) THEN
        RAISE EXCEPTION 'legacy activity sport does not match its planned session'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT owner_id, activity_id
        FROM stage2a_legacy_activity_import
        GROUP BY owner_id, activity_id
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION 'legacy activity is referenced by multiple planned sessions'
            USING ERRCODE = '23505';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        JOIN planned_session_activities existing
          ON existing.owner_id = l.owner_id AND existing.activity_id = l.activity_id
        WHERE existing.session_id <> l.session_id OR existing.position <> 0
    ) OR EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        JOIN planned_session_activities existing
          ON existing.session_id = l.session_id AND existing.activity_id = l.activity_id
        WHERE existing.owner_id <> l.owner_id OR existing.position <> 0
    ) OR EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        JOIN planned_session_activities existing
          ON existing.session_id = l.session_id AND existing.position = 0
        WHERE existing.owner_id <> l.owner_id OR existing.activity_id <> l.activity_id
    ) THEN
        RAISE EXCEPTION 'legacy activity conflicts with an existing session link'
            USING ERRCODE = '23505';
    END IF;
END
$$;

CREATE TEMP TABLE stage2a_legacy_plan_snapshots ON COMMIT DROP AS
SELECT
    p.id AS plan_id,
    p.owner_id,
    p.revision,
    jsonb_build_object(
        'plan', TO_JSONB(p),
        'sessions', COALESCE((
            SELECT JSONB_AGG(TO_JSONB(ps) ORDER BY ps.session_date, ps.sequence, ps.id)
            FROM planned_sessions ps
            WHERE ps.training_plan_id = p.id AND ps.owner_id = p.owner_id
        ), '[]'::jsonb)
    ) AS snapshot
FROM training_plans p
JOIN (
    SELECT DISTINCT plan_id FROM stage2a_legacy_activity_import
) affected ON affected.plan_id = p.id;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM stage2a_legacy_plan_snapshots s
        JOIN training_plan_revisions existing
          ON existing.plan_id = s.plan_id AND existing.revision = s.revision
        WHERE existing.owner_id <> s.owner_id
           OR existing.snapshot <> s.snapshot
           OR existing.actor_id <> 'migration:20261211'
           OR existing.change_summary <> 'Import legacy completed_activity_id links'
    ) THEN
        RAISE EXCEPTION 'legacy plan snapshot conflicts with an existing revision'
            USING ERRCODE = '23505';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM stage2a_legacy_activity_import l
        JOIN training_plan_activity_audit existing
          ON existing.id = 'legacy-import:' || MD5(
              JSONB_BUILD_ARRAY(l.owner_id, l.plan_id, l.session_id, l.activity_id::text)::text
          )
        WHERE existing.owner_id <> l.owner_id
           OR existing.plan_id <> l.plan_id
           OR existing.session_id <> l.session_id
           OR existing.activity_id IS DISTINCT FROM l.activity_id
           OR existing.actor_id <> 'migration:20261211'
           OR existing.action <> 'legacy_import'
           OR existing.details <> JSONB_BUILD_OBJECT(
               'legacy_completed_activity_id', l.legacy_value,
               'revision', l.revision
           )
    ) THEN
        RAISE EXCEPTION 'legacy import audit conflicts with an existing event'
            USING ERRCODE = '23505';
    END IF;
END
$$;

INSERT INTO training_plan_revisions (
    plan_id, owner_id, revision, snapshot, actor_id, change_summary
)
SELECT
    s.plan_id, s.owner_id, s.revision, s.snapshot,
    'migration:20261211', 'Import legacy completed_activity_id links'
FROM stage2a_legacy_plan_snapshots s
WHERE NOT EXISTS (
    SELECT 1 FROM training_plan_revisions existing
    WHERE existing.plan_id = s.plan_id AND existing.revision = s.revision
);

INSERT INTO planned_session_activities (owner_id, session_id, activity_id, position)
SELECT l.owner_id, l.session_id, l.activity_id, 0
FROM stage2a_legacy_activity_import l
WHERE NOT EXISTS (
    SELECT 1 FROM planned_session_activities existing
    WHERE existing.owner_id = l.owner_id
      AND existing.session_id = l.session_id
      AND existing.activity_id = l.activity_id
      AND existing.position = 0
);

INSERT INTO training_plan_activity_audit (
    id, owner_id, plan_id, session_id, activity_id, actor_id, action, details
)
SELECT
    'legacy-import:' || MD5(
        JSONB_BUILD_ARRAY(l.owner_id, l.plan_id, l.session_id, l.activity_id::text)::text
    ),
    l.owner_id,
    l.plan_id,
    l.session_id,
    l.activity_id,
    'migration:20261211',
    'legacy_import',
    JSONB_BUILD_OBJECT(
        'legacy_completed_activity_id', l.legacy_value,
        'revision', l.revision
    )
FROM stage2a_legacy_activity_import l
WHERE NOT EXISTS (
    SELECT 1 FROM training_plan_activity_audit existing
    WHERE existing.id = 'legacy-import:' || MD5(
        JSONB_BUILD_ARRAY(l.owner_id, l.plan_id, l.session_id, l.activity_id::text)::text
    )
);

COMMIT;