-- One cell's game state. Players live in the global database, so nothing here references users.
-- Every statement must be safe to run again. Checks against the catalog use current_schema(),
-- since a cell can share a database with the global tables.

CREATE TABLE IF NOT EXISTS lobbies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL CHECK (kind IN ('duel', 'solo', 'open')),
    pool TEXT CHECK (pool IN ('guest', 'account')),
    status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    open_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ,
    event_seq BIGINT NOT NULL DEFAULT 0,
    requested_difficulty TEXT,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- The match or request that made the lobby. A retried create returns the same lobby.
    create_key TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS lobbies_create_key ON lobbies (create_key);
CREATE INDEX IF NOT EXISTS lobbies_open_idx ON lobbies (status, open_until);
CREATE INDEX IF NOT EXISTS lobbies_checked_idx ON lobbies (status, checked_at);

CREATE TABLE IF NOT EXISTS lobby_members (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    user_id UUID NOT NULL,
    display_name TEXT,
    PRIMARY KEY (lobby_id, user_id)
);

CREATE INDEX IF NOT EXISTS lobby_members_user_idx ON lobby_members (user_id);

CREATE TABLE IF NOT EXISTS rounds (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    round_number INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('warming', 'counting_down', 'live', 'resolved')),
    target_text TEXT,
    target_article TEXT,
    difficulty TEXT,
    limit_seconds INTEGER,
    winner_id UUID,
    end_reason TEXT,
    report_secret_hash TEXT,
    scan_published BOOLEAN NOT NULL DEFAULT FALSE,
    scan_published_at TIMESTAMPTZ,
    scan_attempts INTEGER NOT NULL DEFAULT 0,
    has_frame BOOLEAN NOT NULL DEFAULT FALSE,
    warming_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    counting_down_at TIMESTAMPTZ,
    live_at TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    UNIQUE (lobby_id, round_number)
);

CREATE INDEX IF NOT EXISTS rounds_lobby_idx ON rounds (lobby_id, round_number);
CREATE UNIQUE INDEX IF NOT EXISTS rounds_one_unresolved ON rounds (lobby_id) WHERE status <> 'resolved';
CREATE INDEX IF NOT EXISTS rounds_unresolved_idx ON rounds (status) WHERE status <> 'resolved';

CREATE TABLE IF NOT EXISTS round_participants (
    round_id UUID NOT NULL REFERENCES rounds (id),
    user_id UUID NOT NULL,
    rating_before INTEGER,
    rating_after INTEGER,
    PRIMARY KEY (round_id, user_id)
);

CREATE INDEX IF NOT EXISTS round_participants_user_idx ON round_participants (user_id);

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

CREATE TABLE IF NOT EXISTS lobby_events (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    seq BIGINT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB NOT NULL,
    -- Set when the event is for one player only.
    user_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (lobby_id, seq)
);

CREATE TABLE IF NOT EXISTS outbox (
    id BIGSERIAL PRIMARY KEY,
    relay TEXT NOT NULL,
    routing_key TEXT NOT NULL,
    body JSONB NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    attempted_at TIMESTAMPTZ NOT NULL DEFAULT '-infinity',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS outbox_due_idx ON outbox (relay, attempted_at, id);
