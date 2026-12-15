-- Lobbies have no owners. The "open" kind can be joined by anyone with its link.
ALTER TABLE lobbies DROP COLUMN IF EXISTS owner_id;

ALTER TABLE lobbies DROP CONSTRAINT IF EXISTS lobbies_kind_check;
-- Older databases hold lobbies of a kind that no longer exists.
UPDATE lobbies SET kind = 'duel' WHERE kind NOT IN ('duel', 'solo', 'open');
ALTER TABLE lobbies ADD CONSTRAINT lobbies_kind_check CHECK (kind IN ('duel', 'solo', 'open'));

-- An earlier draft flagged open lobbies with a column instead of a kind.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'lobbies' AND column_name = 'is_open'
    ) THEN
        UPDATE lobbies SET kind = 'open' WHERE is_open;
        ALTER TABLE lobbies DROP COLUMN is_open;
    END IF;
END $$;
