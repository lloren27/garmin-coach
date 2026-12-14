BEGIN;
CREATE TABLE IF NOT EXISTS training_plan_job_contexts (
    job_id text PRIMARY KEY REFERENCES coach_ai_jobs(id) ON DELETE CASCADE,
    owner_id text NOT NULL,
    captured_at timestamptz NOT NULL,
    plans jsonb NOT NULL CHECK (jsonb_typeof(plans) = 'array')
);
CREATE OR REPLACE FUNCTION prevent_training_plan_job_context_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'training plan job contexts are immutable';
END;
$$;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'training_plan_job_contexts'::regclass
                   AND tgname = 'training_plan_job_context_immutable' AND NOT tgisinternal) THEN
        CREATE TRIGGER training_plan_job_context_immutable BEFORE UPDATE ON training_plan_job_contexts
            FOR EACH ROW EXECUTE FUNCTION prevent_training_plan_job_context_update();
    END IF;
END;
$$;
COMMIT;
