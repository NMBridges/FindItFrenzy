CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL CHECK (kind IN ('guest', 'account')),
    email TEXT UNIQUE,
    password_hash TEXT,
    display_name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users (id),
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS ratings (
    user_id UUID PRIMARY KEY REFERENCES users (id),
    rating INT NOT NULL DEFAULT 1000,
    wins INT NOT NULL DEFAULT 0,
    losses INT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS violations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users (id),
    game_id UUID NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS queue_entries (
    user_id UUID PRIMARY KEY REFERENCES users (id),
    pool TEXT NOT NULL CHECK (pool IN ('guest', 'account')),
    enqueued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS media_nodes (
    id TEXT PRIMARY KEY,
    base_url TEXT NOT NULL,
    advertise_host TEXT NOT NULL DEFAULT '',
    load INT NOT NULL DEFAULT 0,
    last_heartbeat TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS matches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pool TEXT NOT NULL CHECK (pool IN ('guest', 'account')),
    status TEXT NOT NULL CHECK (status IN ('live', 'open', 'closed')),
    player_a UUID NOT NULL REFERENCES users (id),
    player_b UUID NOT NULL REFERENCES users (id),
    target_text TEXT,
    winner_id UUID,
    end_reason TEXT,
    rating_a_before INT,
    rating_a_after INT,
    rating_b_before INT,
    rating_b_after INT,
    victory_frame_key TEXT,
    victory_outline_key TEXT,
    media_node_id TEXT,
    left_a BOOLEAN NOT NULL DEFAULT FALSE,
    left_b BOOLEAN NOT NULL DEFAULT FALSE,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    open_until TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS solo_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users (id),
    difficulty TEXT NOT NULL,
    limit_seconds INT NOT NULL,
    target_text TEXT,
    outcome TEXT,
    victory_frame_key TEXT,
    victory_outline_key TEXT,
    media_node_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('live', 'closed')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    deadline_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS applied_results (
    match_id UUID PRIMARY KEY,
    rating_a_before INT NOT NULL,
    rating_a_after INT NOT NULL,
    rating_b_before INT NOT NULL,
    rating_b_after INT NOT NULL
);

CREATE INDEX IF NOT EXISTS queue_pool_idx ON queue_entries (pool, enqueued_at);
CREATE INDEX IF NOT EXISTS matches_status_idx ON matches (status, open_until);
CREATE INDEX IF NOT EXISTS solo_live_idx ON solo_runs (status, deadline_at);
