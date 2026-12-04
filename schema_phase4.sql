-- Phase 4: per-segment AML thresholds + rule-version audit.
-- Fresh DB: loaded automatically by docker compose. Existing DB: apply once (see README).

-- Segment comes from onboarding (KYC) in a real bank: a payroll account legitimately
-- behaves very differently from a personal one.
ALTER TABLE accounts
    ADD COLUMN segment text NOT NULL DEFAULT 'personal'
    CHECK (segment IN ('personal', 'business'));

-- Which version of the rules raised the alert (auditability when rules change).
ALTER TABLE alerts
    ADD COLUMN ruleset text NOT NULL DEFAULT 'v1';
