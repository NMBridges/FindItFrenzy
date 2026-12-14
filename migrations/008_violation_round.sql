DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'violations' AND column_name = 'game_id'
    ) THEN
        ALTER TABLE violations RENAME COLUMN game_id TO round_id;
    END IF;
END $$;
