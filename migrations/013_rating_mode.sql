ALTER TABLE ratings ADD COLUMN IF NOT EXISTS mode TEXT;
ALTER TABLE ratings ADD COLUMN IF NOT EXISTS difficulty TEXT;

ALTER TABLE ratings ADD COLUMN IF NOT EXISTS id UUID DEFAULT gen_random_uuid();

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'ratings'::regclass
          AND conname = 'ratings_pkey'
          AND pg_get_constraintdef(oid) = 'PRIMARY KEY (user_id)'
    ) THEN
        ALTER TABLE ratings DROP CONSTRAINT ratings_pkey;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'ratings'::regclass AND conname = 'ratings_pkey'
    ) THEN
        ALTER TABLE ratings ALTER COLUMN id SET NOT NULL;
        ALTER TABLE ratings ADD PRIMARY KEY (id);
    END IF;
END $$;

ALTER TABLE ratings ALTER COLUMN mode SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'ratings'::regclass AND conname = 'ratings_user_mode_difficulty'
    ) THEN
        ALTER TABLE ratings
            ADD CONSTRAINT ratings_user_mode_difficulty
            UNIQUE NULLS NOT DISTINCT (user_id, mode, difficulty);
    END IF;
END $$;

ALTER TABLE ratings DROP CONSTRAINT IF EXISTS ratings_mode_check;
ALTER TABLE ratings
    ADD CONSTRAINT ratings_mode_check CHECK (mode IN ('duel', 'solo'));

ALTER TABLE ratings DROP CONSTRAINT IF EXISTS ratings_difficulty_check;
ALTER TABLE ratings
    ADD CONSTRAINT ratings_difficulty_check CHECK (
        (mode = 'duel' AND difficulty IS NULL)
        OR (mode = 'solo' AND difficulty IN ('easy', 'medium', 'hard', 'impossible'))
    );

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'applied_results' AND column_name = 'match_id'
    ) THEN
        ALTER TABLE applied_results RENAME COLUMN match_id TO round_id;
    END IF;
END $$;
