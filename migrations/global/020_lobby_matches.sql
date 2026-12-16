-- A lobby matchmaking decided to make. The outbox relay creates it and then tells the players,
-- so a crash between pairing and creating the lobby loses nobody's match.
CREATE TABLE IF NOT EXISTS lobby_matches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL CHECK (kind IN ('duel', 'solo', 'open')),
    user_ids UUID[] NOT NULL,
    display_names TEXT[] NOT NULL,
    difficulty TEXT,
    lobby_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ready_at TIMESTAMPTZ
);

-- A paired entry stays until the player queues again or leaves, so a reconnecting client finds its match.
ALTER TABLE queue_entries
    ADD COLUMN IF NOT EXISTS match_id UUID REFERENCES lobby_matches (id),
    ADD COLUMN IF NOT EXISTS matched_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS queue_waiting_idx ON queue_entries (enqueued_at, user_id) WHERE match_id IS NULL;

-- The lobby reports a violation through its outbox, which can deliver it twice.
DELETE FROM violations a
USING violations b
WHERE a.user_id = b.user_id AND a.round_id = b.round_id AND a.reason = b.reason AND a.ctid > b.ctid;
CREATE UNIQUE INDEX IF NOT EXISTS violations_once ON violations (user_id, round_id, reason);
