-- Regional cells under the global layer. Cells run lobbies; the global database keeps where each
-- lobby lives and what every finished round meant for its players.

CREATE TABLE IF NOT EXISTS cells (
    cell_id TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    -- Where browsers open lobby sockets. Empty means the same origin as the global API.
    gateway_url TEXT NOT NULL DEFAULT '',
    -- Where the global layer calls the cell.
    internal_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'draining')),
    lobby_cap INTEGER NOT NULL DEFAULT 500,
    open_lobbies INTEGER NOT NULL DEFAULT 0,
    participants INTEGER NOT NULL DEFAULT 0,
    live_rounds INTEGER NOT NULL DEFAULT 0,
    scan_backlog INTEGER NOT NULL DEFAULT 0,
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS lobby_directory (
    lobby_id UUID PRIMARY KEY,
    cell_id TEXT NOT NULL REFERENCES cells (cell_id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ
);

ALTER TABLE cells ADD COLUMN IF NOT EXISTS live_rounds INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS lobby_directory_open_idx ON lobby_directory (cell_id) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS lobby_directory_created_idx ON lobby_directory (created_at);

-- Every finished round, rated or not, as its cell reported it.
CREATE TABLE IF NOT EXISTS round_history (
    round_id UUID PRIMARY KEY,
    cell_id TEXT NOT NULL,
    lobby_id UUID NOT NULL,
    kind TEXT NOT NULL,
    -- 'duel' or 'solo' when the round counted for a rating, otherwise empty.
    mode TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    target_article TEXT NOT NULL DEFAULT '',
    difficulty TEXT NOT NULL DEFAULT '',
    winner_id UUID,
    end_reason TEXT NOT NULL DEFAULT '',
    frame_key TEXT,
    outline_key TEXT,
    started_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS round_history_players (
    round_id UUID NOT NULL REFERENCES round_history (round_id),
    user_id UUID NOT NULL,
    rating_before INTEGER,
    rating_after INTEGER,
    PRIMARY KEY (round_id, user_id)
);

CREATE INDEX IF NOT EXISTS round_history_players_user_idx ON round_history_players (user_id);
CREATE INDEX IF NOT EXISTS round_history_started_idx ON round_history (started_at);

ALTER TABLE queue_entries ADD COLUMN IF NOT EXISTS region TEXT NOT NULL DEFAULT '';
ALTER TABLE lobby_matches ADD COLUMN IF NOT EXISTS region TEXT NOT NULL DEFAULT '';
ALTER TABLE lobby_matches ADD COLUMN IF NOT EXISTS cell_id TEXT;

CREATE TABLE IF NOT EXISTS migration_marks (
    name TEXT PRIMARY KEY,
    done_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Rounds played before the split keep their history. Their lobbies stay in the old tables and
-- count as closed, so only a round's winner can still see its frame.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM migration_marks WHERE name = 'round_history_backfill') THEN
        RETURN;
    END IF;
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = current_schema() AND table_name = 'rounds'
    ) THEN
        INSERT INTO round_history (
            round_id, cell_id, lobby_id, kind, mode, target, target_article, difficulty,
            winner_id, end_reason, frame_key, outline_key, started_at, resolved_at
        )
        SELECT
            r.id,
            'legacy',
            r.lobby_id,
            l.kind,
            CASE
                WHEN l.kind = 'duel' AND (SELECT count(*) FROM round_participants p WHERE p.round_id = r.id) = 2
                     AND r.winner_id IS NOT NULL THEN 'duel'
                WHEN l.kind = 'solo' AND r.end_reason IN ('found', 'timeout') AND r.difficulty IS NOT NULL THEN 'solo'
                ELSE ''
            END,
            COALESCE(r.target_text, ''),
            COALESCE(r.target_article, ''),
            COALESCE(r.difficulty, ''),
            r.winner_id,
            COALESCE(r.end_reason, ''),
            CASE WHEN r.has_frame THEN 'victory_frames/' || r.lobby_id || '/' || r.id || '.jpg' END,
            CASE WHEN r.has_frame THEN 'victory_outlines/' || r.lobby_id || '/' || r.id || '.json' END,
            r.warming_at,
            r.resolved_at
        FROM rounds r
        JOIN lobbies l ON l.id = r.lobby_id
        WHERE r.status = 'resolved'
        ON CONFLICT (round_id) DO NOTHING;

        INSERT INTO round_history_players (round_id, user_id, rating_before, rating_after)
        SELECT p.round_id, p.user_id, p.rating_before, p.rating_after
        FROM round_participants p
        JOIN round_history h ON h.round_id = p.round_id
        ON CONFLICT (round_id, user_id) DO NOTHING;
    END IF;
    INSERT INTO migration_marks (name) VALUES ('round_history_backfill');
END $$;
