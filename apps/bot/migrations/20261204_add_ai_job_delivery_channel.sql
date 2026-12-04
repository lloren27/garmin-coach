ALTER TABLE coach_ai_jobs
    ADD COLUMN IF NOT EXISTS delivery_channel text;

UPDATE coach_ai_jobs SET delivery_channel = 'telegram' WHERE delivery_channel IS NULL;

ALTER TABLE coach_ai_jobs
    ALTER COLUMN delivery_channel SET DEFAULT 'telegram',
    ALTER COLUMN delivery_channel SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'coach_ai_jobs'::regclass
          AND conname = 'coach_ai_jobs_delivery_channel_valid'
    ) THEN
        ALTER TABLE coach_ai_jobs
            ADD CONSTRAINT coach_ai_jobs_delivery_channel_valid
            CHECK (delivery_channel IN ('telegram', 'web'));
    END IF;
END
$$;
