-- Messages written in the same transaction as the change they announce. src/common/outbox.py sends them.
CREATE TABLE IF NOT EXISTS outbox (
    id BIGSERIAL PRIMARY KEY,
    -- The service whose relay sends the message, when several share a database.
    relay TEXT NOT NULL,
    routing_key TEXT NOT NULL,
    body JSONB NOT NULL,
    attempts INT NOT NULL DEFAULT 0,
    attempted_at TIMESTAMPTZ NOT NULL DEFAULT '-infinity',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS outbox_due_idx ON outbox (relay, attempted_at, id);

-- Round results had an outbox of their own.
DO $$
BEGIN
    IF to_regclass('result_outbox') IS NOT NULL THEN
        INSERT INTO outbox (relay, routing_key, body)
        SELECT 'lobby', 'queue:leaderboard.rounds', body FROM result_outbox ORDER BY attempted_at;
        DROP TABLE result_outbox;
    END IF;
END $$;
