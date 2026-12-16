-- A lobby is open or closed. Whether a round is running is read from rounds.
ALTER TABLE lobbies DROP CONSTRAINT IF EXISTS lobbies_status_check;
UPDATE lobbies SET status = 'open' WHERE status NOT IN ('open', 'closed');
ALTER TABLE lobbies ADD CONSTRAINT lobbies_status_check CHECK (status IN ('open', 'closed'));
ALTER TABLE lobbies DROP COLUMN IF EXISTS active_round;
ALTER TABLE lobbies DROP COLUMN IF EXISTS difficulty;

-- A round moves warming -> counting_down -> live -> resolved, with one timestamp per state.
DROP INDEX IF EXISTS rounds_one_live;
ALTER TABLE rounds DROP CONSTRAINT IF EXISTS rounds_status_check;
ALTER TABLE rounds
    ADD COLUMN IF NOT EXISTS warming_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS counting_down_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS live_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'rounds' AND column_name = 'started_at'
    ) THEN
        UPDATE rounds
        SET warming_at = started_at,
            live_at = clock_started_at,
            resolved_at = ended_at,
            status = CASE
                WHEN status = 'ended' THEN 'resolved'
                WHEN clock_started_at IS NOT NULL THEN 'live'
                ELSE 'warming'
            END;
    END IF;
END $$;

ALTER TABLE rounds
    DROP COLUMN IF EXISTS started_at,
    DROP COLUMN IF EXISTS clock_started_at,
    DROP COLUMN IF EXISTS ended_at,
    DROP COLUMN IF EXISTS deadline_at,
    DROP COLUMN IF EXISTS victory_frame_key,
    DROP COLUMN IF EXISTS victory_outline_key;

ALTER TABLE rounds ALTER COLUMN warming_at SET DEFAULT now();
ALTER TABLE rounds ALTER COLUMN warming_at SET NOT NULL;
ALTER TABLE rounds ADD CONSTRAINT rounds_status_check
    CHECK (status IN ('warming', 'counting_down', 'live', 'resolved'));

CREATE UNIQUE INDEX IF NOT EXISTS rounds_one_unresolved ON rounds (lobby_id) WHERE status <> 'resolved';
