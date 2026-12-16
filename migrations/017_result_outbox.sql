-- A resolved round's result for the leaderboard, held until the results queue accepts it.
-- It is written in the transaction that resolves the round, so a result cannot be lost between the two.
CREATE TABLE IF NOT EXISTS result_outbox (
    round_id UUID PRIMARY KEY REFERENCES rounds (id),
    body JSONB NOT NULL,
    attempted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS result_outbox_attempted_idx ON result_outbox (attempted_at);
