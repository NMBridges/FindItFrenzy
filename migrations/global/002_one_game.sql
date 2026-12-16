CREATE TABLE IF NOT EXISTS active_games (
    user_id UUID PRIMARY KEY REFERENCES users (id),
    game_id UUID NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('match', 'solo'))
);

CREATE INDEX IF NOT EXISTS active_games_game_idx ON active_games (game_id);

CREATE UNIQUE INDEX IF NOT EXISTS solo_one_live_per_user
    ON solo_runs (user_id) WHERE status = 'live';

INSERT INTO active_games (user_id, game_id, mode)
SELECT player_a, id, 'match' FROM matches WHERE status = 'live'
ON CONFLICT (user_id) DO NOTHING;

INSERT INTO active_games (user_id, game_id, mode)
SELECT player_b, id, 'match' FROM matches WHERE status = 'live'
ON CONFLICT (user_id) DO NOTHING;

INSERT INTO active_games (user_id, game_id, mode)
SELECT user_id, id, 'solo' FROM solo_runs WHERE status = 'live'
ON CONFLICT (user_id) DO NOTHING;
