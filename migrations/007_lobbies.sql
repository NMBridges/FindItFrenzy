CREATE TABLE IF NOT EXISTS lobbies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL CHECK (kind IN ('duel', 'solo')),
    pool TEXT CHECK (pool IN ('guest', 'account')),
    status TEXT NOT NULL CHECK (status IN ('live', 'open', 'closed')),
    open_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS lobby_members (
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    user_id UUID NOT NULL REFERENCES users (id),
    joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    left_at TIMESTAMPTZ,
    rematch_vote BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (lobby_id, user_id)
);

CREATE TABLE IF NOT EXISTS rounds (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    lobby_id UUID NOT NULL REFERENCES lobbies (id),
    round_number INT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('live', 'ended')),
    target_text TEXT,
    target_article TEXT,
    difficulty TEXT,
    limit_seconds INT,
    deadline_at TIMESTAMPTZ,
    winner_id UUID,
    end_reason TEXT,
    victory_frame_key TEXT,
    victory_outline_key TEXT,
    report_secret_hash TEXT,
    scanner_joined BOOLEAN NOT NULL DEFAULT FALSE,
    scan_published BOOLEAN NOT NULL DEFAULT FALSE,
    countdown_until TIMESTAMPTZ,
    clock_started_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    UNIQUE (lobby_id, round_number)
);

CREATE TABLE IF NOT EXISTS round_participants (
    round_id UUID NOT NULL REFERENCES rounds (id),
    user_id UUID NOT NULL REFERENCES users (id),
    joined_call BOOLEAN NOT NULL DEFAULT FALSE,
    rating_before INT,
    rating_after INT,
    PRIMARY KEY (round_id, user_id)
);

CREATE TABLE IF NOT EXISTS lobby_seats (
    user_id UUID PRIMARY KEY REFERENCES users (id),
    lobby_id UUID NOT NULL REFERENCES lobbies (id)
);

CREATE INDEX IF NOT EXISTS lobbies_open_idx ON lobbies (status, open_until);
CREATE INDEX IF NOT EXISTS rounds_lobby_idx ON rounds (lobby_id, round_number);
CREATE UNIQUE INDEX IF NOT EXISTS rounds_one_live ON rounds (lobby_id) WHERE status = 'live';
CREATE INDEX IF NOT EXISTS round_participants_user_idx ON round_participants (user_id);
