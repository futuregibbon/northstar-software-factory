-- Per-event retry state and dead-letter marker for the relay.
ALTER TABLE northstar.outbox
    ADD COLUMN attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN last_error text,
    ADD COLUMN next_attempt_at timestamptz(6),
    ADD COLUMN dead_lettered_at timestamptz(6);

GRANT UPDATE (attempts, last_error, next_attempt_at, dead_lettered_at) ON northstar.outbox TO northstar_app;
