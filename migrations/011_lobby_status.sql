ALTER TABLE lobbies DROP CONSTRAINT IF EXISTS lobbies_status_check;
ALTER TABLE lobbies ADD CONSTRAINT lobbies_status_check CHECK (status IN ('live', 'open', 'closed'));
