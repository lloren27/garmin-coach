-- Run in a coordinated maintenance window with all plan writers stopped.
-- Stage 2a writers cannot run against this schema after the NOT NULL change.
BEGIN;
CREATE TABLE IF NOT EXISTS planned_session_components (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    session_id text NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    sport text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, session_id, id),
    CONSTRAINT planned_session_components_owner_session_position_key
        UNIQUE (owner_id, session_id, position) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_id, session_id)
        REFERENCES planned_sessions(owner_id, id) ON DELETE CASCADE
);

INSERT INTO planned_session_components (owner_id, session_id, position, sport)
SELECT ps.owner_id, ps.id, 0, ps.sport
FROM planned_sessions ps
WHERE NOT EXISTS (
    SELECT 1 FROM planned_session_components c
    WHERE c.owner_id = ps.owner_id AND c.session_id = ps.id
);

ALTER TABLE planned_session_activities
    ADD COLUMN IF NOT EXISTS component_id uuid;
ALTER TABLE planned_session_activities
    ADD COLUMN IF NOT EXISTS substitution_confirmed boolean NOT NULL DEFAULT false;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM planned_session_activities psa
        JOIN planned_sessions ps ON ps.owner_id = psa.owner_id AND ps.id = psa.session_id
        JOIN activities a ON a.owner_id = psa.owner_id AND a.id = psa.activity_id
        WHERE psa.component_id IS NULL AND ((CASE WHEN lower(btrim(a.sport)) IN ('running','trail_running','track_running','treadmill_running','run') THEN 'running' WHEN lower(btrim(a.sport)) IN ('cycling','road_biking','mountain_biking','gravel_cycling','indoor_cycling','virtual_ride','bike','cycling_virtual') THEN 'cycling' WHEN lower(btrim(a.sport)) IN ('lap_swimming','open_water_swimming','swimming','pool_swimming') THEN 'swimming' WHEN lower(btrim(a.sport)) IN ('strength_training','strength') THEN 'strength' WHEN lower(btrim(a.sport)) IN ('multisport','multi_sport','triathlon','duathlon','brick') THEN 'multisport' ELSE lower(btrim(a.sport)) END) IS DISTINCT FROM (CASE WHEN lower(btrim(ps.sport)) IN ('running','trail_running','track_running','treadmill_running','run') THEN 'running' WHEN lower(btrim(ps.sport)) IN ('cycling','road_biking','mountain_biking','gravel_cycling','indoor_cycling','virtual_ride','bike','cycling_virtual') THEN 'cycling' WHEN lower(btrim(ps.sport)) IN ('lap_swimming','open_water_swimming','swimming','pool_swimming') THEN 'swimming' WHEN lower(btrim(ps.sport)) IN ('strength_training','strength') THEN 'strength' WHEN lower(btrim(ps.sport)) IN ('multisport','multi_sport','triathlon','duathlon','brick') THEN 'multisport' ELSE lower(btrim(ps.sport)) END) OR (CASE WHEN lower(btrim(a.sport)) IN ('running','trail_running','track_running','treadmill_running','run') THEN 'running' WHEN lower(btrim(a.sport)) IN ('cycling','road_biking','mountain_biking','gravel_cycling','indoor_cycling','virtual_ride','bike','cycling_virtual') THEN 'cycling' WHEN lower(btrim(a.sport)) IN ('lap_swimming','open_water_swimming','swimming','pool_swimming') THEN 'swimming' WHEN lower(btrim(a.sport)) IN ('strength_training','strength') THEN 'strength' WHEN lower(btrim(a.sport)) IN ('multisport','multi_sport','triathlon','duathlon','brick') THEN 'multisport' ELSE lower(btrim(a.sport)) END) = 'multisport')
    ) THEN
        RAISE EXCEPTION 'Cannot assign historical cross-sport link without substitution confirmation';
    END IF;
END $$;

UPDATE planned_session_activities psa
SET component_id = c.id
FROM planned_session_components c
WHERE psa.component_id IS NULL
  AND c.owner_id = psa.owner_id
  AND c.session_id = psa.session_id
  AND c.position = 0;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM planned_session_activities WHERE component_id IS NULL) THEN
        RAISE EXCEPTION 'Cannot assign all activity links to components';
    END IF;
END $$;

ALTER TABLE planned_session_activities
    ALTER COLUMN component_id SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'planned_session_activities'::regclass
          AND conname = 'planned_session_activities_component_fkey'
    ) THEN
        ALTER TABLE planned_session_activities
            ADD CONSTRAINT planned_session_activities_component_fkey
            FOREIGN KEY (owner_id, session_id, component_id)
            REFERENCES planned_session_components(owner_id, session_id, id);
    END IF;
END $$;

ALTER TABLE training_plan_activity_audit
    DROP CONSTRAINT IF EXISTS training_plan_activity_audit_action_check;
ALTER TABLE training_plan_activity_audit
    ADD CONSTRAINT training_plan_activity_audit_action_check
    CHECK (action IN ('linked', 'unlinked', 'result_changed', 'component_added', 'component_removed'));

CREATE INDEX IF NOT EXISTS planned_session_activities_component_idx
    ON planned_session_activities (owner_id, session_id, component_id);
COMMIT;
