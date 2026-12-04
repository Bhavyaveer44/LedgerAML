"""AML monitoring: reads outbox events, applies rules, raises explainable alerts.

An alert is a lead for a human analyst, not proof of anything.
Amounts are paise.
"""
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from psycopg.types.json import Jsonb

from .db import pool
from .ledger import TREASURY_ID, LedgerError


# ---- Rule configuration (illustrative values) ----------------------------------
@dataclass(frozen=True)
class Profile:
    """Thresholds for one account segment."""
    large: int            # a single amount at/above this is "large"; also the reporting limit
    struct_low: int       # "just under the limit" band is [struct_low, large)
    velocity: int         # this many transfers in 24h is a burst
    split_min_count: int  # this many sub-limit payments in 24h that add up to >= large
    pass_min_inflow: int  # received this much from others in 30 min...


PERSONAL = Profile(large=5_000_000, struct_low=4_500_000, velocity=5,
                   split_min_count=4, pass_min_inflow=1_000_000)       # Rs 50k / 45k / 5 / 4 / 10k
BUSINESS = Profile(large=50_000_000, struct_low=45_000_000, velocity=50,
                   split_min_count=50, pass_min_inflow=10_000_000)     # Rs 5L / 4.5L / 50 / 50 / 1L
PROFILES = {"personal": PERSONAL, "business": BUSINESS}

REPORT_THRESHOLD = PERSONAL.large  # kept for tests/docs
STRUCTURING_MIN_COUNT = 3          # 3+ amounts just under the limit in 24h
PASS_THROUGH_RATIO = 0.9           # ...and 90%+ of what came in goes straight out

WEIGHTS = {"LARGE_TRANSFER": 30, "VELOCITY": 25, "STRUCTURING": 60,
           "PASS_THROUGH": 50, "SPLIT_PAYMENTS": 35}
ALERT_SCORE = 50  # weak signals add up: raise an alert at this score


@dataclass(frozen=True)
class Ruleset:
    name: str
    segmented: bool   # use per-segment thresholds (else everyone is treated as personal)
    split_rule: bool  # include SPLIT_PAYMENTS


RULESETS = {
    "v1": Ruleset("v1", segmented=False, split_rule=False),  # Phase 2 behaviour
    "v2": Ruleset("v2", segmented=True, split_rule=True),    # Phase 4
}
CURRENT = "v2"


class AlertNotFound(LedgerError):
    status_code, code = 404, "alert_not_found"


class AlertAlreadyReviewed(LedgerError):
    status_code, code = 409, "alert_already_reviewed"


def _rs(x: int) -> str:
    return f"{x / 100:,.2f}"


def score_transfer(conn, transfer_id: UUID, ruleset: Ruleset) -> dict | None:
    """Read-only: score one transfer under a ruleset. Returns None if it doesn't exist."""
    t = conn.execute(
        """SELECT t.id, t.from_account, t.to_account, t.amount_minor, t.created_at,
                  fa.segment AS from_segment, ta.segment AS to_segment
           FROM transfers t
           JOIN accounts fa ON fa.id = t.from_account
           JOIN accounts ta ON ta.id = t.to_account
           WHERE t.id = %s""",
        (transfer_id,),
    ).fetchone()
    if t is None:
        return None

    # Deposits come from the treasury, so the account under review is the receiver.
    deposit = t["from_account"] == TREASURY_ID
    subject = t["to_account"] if deposit else t["from_account"]
    segment = t["to_segment"] if deposit else t["from_segment"]
    prof = PROFILES[segment] if ruleset.segmented else PERSONAL
    kind = "deposits into" if deposit else "transfers from"
    scope = (
        "from_account = %(treasury)s AND to_account = %(subject)s"
        if deposit
        else "from_account = %(subject)s"
    )
    # Windows are measured from THIS transfer's own timestamp (not now()), so
    # re-processing an old event always gives the same answer.
    p = {"subject": subject, "treasury": TREASURY_ID, "ts": t["created_at"],
         "low": prof.struct_low, "high": prof.large}
    amount = t["amount_minor"]
    reasons: list[dict] = []

    def hit(rule: str, text: str):
        reasons.append({"rule": rule, "weight": WEIGHTS[rule], "text": text})

    if amount >= prof.large:
        hit("LARGE_TRANSFER", f"amount {_rs(amount)} is at or above {_rs(prof.large)}")

    n24 = conn.execute(
        f"""SELECT COUNT(*) AS n FROM transfers
            WHERE {scope} AND created_at > %(ts)s - interval '24 hours' AND created_at <= %(ts)s""",
        p,
    ).fetchone()["n"]
    if n24 >= prof.velocity:
        hit("VELOCITY", f"{n24} {kind} this account in 24h (limit {prof.velocity})")

    if prof.struct_low <= amount < prof.large:
        near = conn.execute(
            f"""SELECT COUNT(*) AS n FROM transfers
                WHERE {scope} AND amount_minor >= %(low)s AND amount_minor < %(high)s
                  AND created_at > %(ts)s - interval '24 hours' AND created_at <= %(ts)s""",
            p,
        ).fetchone()["n"]
        if near >= STRUCTURING_MIN_COUNT:
            hit("STRUCTURING", f"{near} amounts just under {_rs(prof.large)} in 24h")

    if ruleset.split_rule and amount < prof.large:
        split = conn.execute(
            f"""SELECT COUNT(*) AS n, COALESCE(SUM(amount_minor), 0)::bigint AS total
                FROM transfers
                WHERE {scope} AND amount_minor < %(high)s
                  AND created_at > %(ts)s - interval '24 hours' AND created_at <= %(ts)s""",
            p,
        ).fetchone()
        if split["n"] >= prof.split_min_count and split["total"] >= prof.large:
            hit("SPLIT_PAYMENTS",
                f"{split['n']} payments in 24h, each under {_rs(prof.large)}, "
                f"adding up to {_rs(split['total'])}")

    if not deposit:
        flow = conn.execute(
            """SELECT
                 (SELECT COALESCE(SUM(amount_minor), 0)::bigint FROM transfers
                   WHERE to_account = %(subject)s AND from_account <> %(treasury)s
                     AND created_at > %(ts)s - interval '30 minutes' AND created_at <= %(ts)s) AS inflow,
                 (SELECT COALESCE(SUM(amount_minor), 0)::bigint FROM transfers
                   WHERE from_account = %(subject)s
                     AND created_at > %(ts)s - interval '30 minutes' AND created_at <= %(ts)s) AS outflow""",
            p,
        ).fetchone()
        if flow["inflow"] >= prof.pass_min_inflow and flow["outflow"] >= PASS_THROUGH_RATIO * flow["inflow"]:
            hit("PASS_THROUGH",
                f"received {_rs(flow['inflow'])} from others and sent out "
                f"{_rs(flow['outflow'])} within 30 minutes")

    return {
        "transfer_id": t["id"], "account_id": subject,
        "score": sum(r["weight"] for r in reasons), "reasons": reasons,
    }


def evaluate(conn, transfer_id: UUID) -> dict | None:
    """Score with the CURRENT ruleset; open an alert (once) if the score is high enough."""
    res = score_transfer(conn, transfer_id, RULESETS[CURRENT])
    if res is None or res["score"] < ALERT_SCORE:
        return None
    # UNIQUE(transfer_id) + DO NOTHING: processing the same event twice is harmless.
    return conn.execute(
        """INSERT INTO alerts (transfer_id, account_id, score, reasons, ruleset)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (transfer_id) DO NOTHING
           RETURNING id, transfer_id, account_id, score, reasons, status""",
        (res["transfer_id"], res["account_id"], res["score"], Jsonb(res["reasons"]), CURRENT),
    ).fetchone()


def process_batch(limit: int = 100) -> int:
    """Consume up to `limit` pending outbox events. Safe to run in several workers at once."""
    with pool.connection() as conn:  # one transaction: alerts + "processed" marks commit together
        events = conn.execute(
            """SELECT id, aggregate_id FROM outbox_events
               WHERE processed_at IS NULL
               ORDER BY id
               LIMIT %s
               FOR UPDATE SKIP LOCKED""",  # rows another worker holds are skipped, not waited on
            (limit,),
        ).fetchall()
        for ev in events:
            evaluate(conn, ev["aggregate_id"])
            conn.execute("UPDATE outbox_events SET processed_at = now() WHERE id = %s", (ev["id"],))
    return len(events)


# ---- Analyst-facing queries ---------------------------------------------------
def list_alerts(status: str | None = None, account_id: UUID | None = None, limit: int = 50) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT id, transfer_id, account_id, score, reasons, status, ruleset, created_at
               FROM alerts
               WHERE (%(status)s::text IS NULL OR status = %(status)s)
                 AND (%(account)s::uuid IS NULL OR account_id = %(account)s)
               ORDER BY created_at DESC, id DESC
               LIMIT %(limit)s""",
            {"status": status, "account": account_id, "limit": limit},
        ).fetchall()


def get_alert(alert_id: int) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT a.id, a.status, a.score, a.reasons, a.ruleset, a.account_id, a.reviewer_note,
                      a.created_at, a.reviewed_at,
                      t.id AS transfer_id, t.from_account, t.to_account, t.amount_minor,
                      t.created_at AS transfer_time
               FROM alerts a JOIN transfers t ON t.id = a.transfer_id
               WHERE a.id = %s""",
            (alert_id,),
        ).fetchone()
    if row is None:
        raise AlertNotFound(f"alert {alert_id} not found")
    return row


def review_alert(alert_id: int, disposition: Literal["cleared", "escalated"], note: str) -> dict:
    with pool.connection() as conn:
        # The WHERE status='open' makes the update atomic: two analysts can't both review it.
        row = conn.execute(
            """UPDATE alerts SET status = %s, reviewer_note = %s, reviewed_at = now()
               WHERE id = %s AND status = 'open'
               RETURNING id, status, reviewer_note, reviewed_at""",
            (disposition, note, alert_id),
        ).fetchone()
        if row is None:
            exists = conn.execute("SELECT 1 FROM alerts WHERE id = %s", (alert_id,)).fetchone()
            if exists is None:
                raise AlertNotFound(f"alert {alert_id} not found")
            raise AlertAlreadyReviewed("alert was already reviewed")
        return row
