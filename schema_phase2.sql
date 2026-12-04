-- Phase 2: transactional outbox + AML alerts.
-- Fresh DB: loaded automatically by docker compose (after schema.sql).
-- Existing DB: apply once (see README).

-- Outbox: one row per "something happened", written in the SAME transaction as the
-- transfer. Consumers (the AML worker) read it later.
CREATE TABLE outbox_events (
    id           bigserial   PRIMARY KEY,
    event_type   text        NOT NULL,
    aggregate_id uuid        NOT NULL,             -- the transfer id; consumers re-read the truth
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
-- Only unprocessed rows are indexed, so polling stays fast as history grows.
CREATE INDEX outbox_pending_idx ON outbox_events (id) WHERE processed_at IS NULL;

-- An alert is a LEAD for a human analyst, never a verdict.
CREATE TABLE alerts (
    id            bigserial   PRIMARY KEY,
    transfer_id   uuid        NOT NULL UNIQUE REFERENCES transfers(id),  -- one alert per transfer
    account_id    uuid        NOT NULL REFERENCES accounts(id),          -- the account under review
    score         integer     NOT NULL,
    reasons       jsonb       NOT NULL,            -- which rules fired and why, in plain words
    status        text        NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'cleared', 'escalated')),
    reviewer_note text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    reviewed_at   timestamptz
);
CREATE INDEX alerts_status_idx  ON alerts (status, created_at DESC);
CREATE INDEX alerts_account_idx ON alerts (account_id);
