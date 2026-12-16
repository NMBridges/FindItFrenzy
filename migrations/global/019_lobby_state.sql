-- Who is in each lobby's call. Kept in step with LiveKit by webhooks and the reconciler.
CREATE TABLE IF NOT EXISTS lobby_presence (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    user_id UUID NOT NULL,
    joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (lobby_id, user_id)
);

CREATE TABLE IF NOT EXISTS rematch_votes (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    user_id UUID NOT NULL,
    difficulty TEXT,
    voted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (lobby_id, user_id)
);

-- Every event a lobby's players see, numbered per lobby so a client can resume where it left off.
CREATE TABLE IF NOT EXISTS lobby_events (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    seq BIGINT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB NOT NULL,
    -- Set when only one player sees the event.
    user_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (lobby_id, seq)
);

ALTER TABLE lobbies
    ADD COLUMN IF NOT EXISTS event_seq BIGINT NOT NULL DEFAULT 0,
    -- The difficulty asked for when the lobby was made, used by its first round.
    ADD COLUMN IF NOT EXISTS requested_difficulty TEXT,
    -- When the reconciler last compared the lobby with its LiveKit room.
    ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Whoever asked for the lobby names the request, so asking again returns the same lobby.
    ADD COLUMN IF NOT EXISTS create_key TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS lobbies_create_key ON lobbies (create_key);

-- A copy of the name, so the lobby never has to read users.
ALTER TABLE lobby_members ADD COLUMN IF NOT EXISTS display_name TEXT;
DO $$
BEGIN
    IF to_regclass('users') IS NOT NULL THEN
        UPDATE lobby_members m SET display_name = u.display_name
        FROM users u
        WHERE u.id = m.user_id AND m.display_name IS NULL;
    END IF;
END $$;

ALTER TABLE rounds
    ADD COLUMN IF NOT EXISTS scan_published_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS scan_attempts INT NOT NULL DEFAULT 0;

-- False when the scanner could not store the winning frame. Every earlier find stored one.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'rounds' AND column_name = 'has_frame'
    ) THEN
        ALTER TABLE rounds ADD COLUMN has_frame BOOLEAN NOT NULL DEFAULT FALSE;
        UPDATE rounds SET has_frame = TRUE WHERE end_reason = 'found';
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS lobbies_checked_idx ON lobbies (status, checked_at);
CREATE INDEX IF NOT EXISTS rounds_unresolved_idx ON rounds (status) WHERE status <> 'resolved';
