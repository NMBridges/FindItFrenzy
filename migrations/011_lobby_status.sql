ALTER TABLE lobbies DROP CONSTRAINT IF EXISTS lobbies_status_check;
UPDATE lobbies SET status = 'idle' WHERE status = 'open';
ALTER TABLE lobbies ADD CONSTRAINT lobbies_status_check CHECK (status IN ('live', 'idle', 'closed'));
