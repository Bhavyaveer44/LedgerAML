-- Money is ALWAYS stored as integer minor units (paise/cents). Never floats.

CREATE TABLE accounts (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_name     text        NOT NULL,
    currency       char(3)     NOT NULL DEFAULT 'INR',
    balance_minor  bigint      NOT NULL DEFAULT 0,      -- cached; ledger_entries is the truth
    allow_negative boolean     NOT NULL DEFAULT false,  -- true only for the TREASURY account
    created_at     timestamptz NOT NULL DEFAULT now(),
    -- last line of defence: even a buggy app cannot overdraw a customer account
    CONSTRAINT no_overdraft CHECK (allow_negative OR balance_minor >= 0)
);

CREATE TABLE transfers (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key text        NOT NULL UNIQUE,        -- makes client retries safe
    from_account    uuid        NOT NULL REFERENCES accounts(id),
    to_account      uuid        NOT NULL REFERENCES accounts(id),
    amount_minor    bigint      NOT NULL CHECK (amount_minor > 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (from_account <> to_account)
);

-- Double entry: every transfer writes two rows, -X on the source and +X on the
-- destination, so the sum of ALL rows is always exactly 0.
CREATE TABLE ledger_entries (
    id           bigserial   PRIMARY KEY,
    transfer_id  uuid        NOT NULL REFERENCES transfers(id),
    account_id   uuid        NOT NULL REFERENCES accounts(id),
    amount_minor bigint      NOT NULL CHECK (amount_minor <> 0),  -- negative = money out
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ledger_entries_account_idx  ON ledger_entries (account_id);
CREATE INDEX ledger_entries_transfer_idx ON ledger_entries (transfer_id);

-- Audit trail: history can never be edited or deleted. Mistakes are fixed by
-- writing a new, opposite transfer.
CREATE FUNCTION forbid_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER entries_append_only   BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER transfers_append_only BEFORE UPDATE OR DELETE ON transfers
    FOR EACH ROW EXECUTE FUNCTION forbid_change();

-- Where deposits come from, so even deposits are balanced double-entry.
INSERT INTO accounts (id, owner_name, allow_negative)
VALUES ('00000000-0000-0000-0000-000000000001', 'TREASURY', true);
