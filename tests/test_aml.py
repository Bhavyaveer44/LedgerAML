import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import aml, ledger
from app.db import pool

T = aml.REPORT_THRESHOLD


def key() -> str:
    return uuid.uuid4().hex


def funded(amount: int) -> dict:
    acct = ledger.create_account("aml-test")
    ledger.deposit(key(), acct["id"], amount)
    return acct


def drain() -> None:
    while aml.process_batch(1000):
        pass


def alerts_for(acct) -> list[dict]:
    drain()
    return aml.list_alerts(account_id=acct["id"])


def rules(alert) -> set[str]:
    return {r["rule"] for r in alert["reasons"]}


def test_normal_transfer_raises_no_alert():
    a, b = funded(1_000_000), ledger.create_account("b")
    ledger.transfer(key(), a["id"], b["id"], 50_000)
    assert alerts_for(a) == []


def test_large_plus_velocity_adds_up_to_an_alert():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(4):  # large each time (30) but not enough alone
        ledger.transfer(key(), a["id"], b["id"], T)
    assert alerts_for(a) == []
    ledger.transfer(key(), a["id"], b["id"], T)  # 5th: LARGE (30) + VELOCITY (25) = 55
    found = alerts_for(a)
    assert len(found) == 1 and rules(found[0]) == {"LARGE_TRANSFER", "VELOCITY"}
    assert found[0]["score"] == 55


def test_structuring_just_under_threshold():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(3):
        ledger.transfer(key(), a["id"], b["id"], T - 300_000)  # 47,000 each, under 50,000
    found = alerts_for(a)
    assert len(found) == 1 and "STRUCTURING" in rules(found[0])


def test_pass_through_money_in_money_straight_out():
    a, b, c = funded(10_000_000), ledger.create_account("b"), ledger.create_account("c")
    ledger.transfer(key(), a["id"], b["id"], 3_000_000)
    ledger.transfer(key(), b["id"], c["id"], 2_900_000)  # 96% of what b just received
    assert alerts_for(a) == []
    found = alerts_for(b)
    assert len(found) == 1 and rules(found[0]) == {"PASS_THROUGH"}


def test_consumer_is_idempotent_and_workers_do_not_double_process():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(3):
        ledger.transfer(key(), a["id"], b["id"], T - 300_000)
    with pool.connection() as conn:
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM outbox_events WHERE processed_at IS NULL"
        ).fetchone()["n"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        done = sum(ex.map(lambda _: aml.process_batch(1000), range(4)))
    assert done == pending  # every event handled exactly once across 4 parallel workers
    assert aml.process_batch(1000) == 0
    assert len(aml.list_alerts(account_id=a["id"])) == 1  # no duplicate alert


def test_review_flow():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(3):
        ledger.transfer(key(), a["id"], b["id"], T - 300_000)
    alert = alerts_for(a)[0]
    detail = aml.get_alert(alert["id"])
    assert detail["status"] == "open" and detail["amount_minor"] == T - 300_000
    done = aml.review_alert(alert["id"], "cleared", "salary split, verified")
    assert done["status"] == "cleared"
    with pytest.raises(aml.AlertAlreadyReviewed):
        aml.review_alert(alert["id"], "escalated", "second opinion")
    with pytest.raises(aml.AlertNotFound):
        aml.review_alert(999_999_999, "cleared", "nope nope")
    assert alert["id"] not in {x["id"] for x in aml.list_alerts(status="open", account_id=a["id"])}


def test_replayed_transfer_creates_no_second_event():
    a, b = funded(10 * T), ledger.create_account("b")
    k = key()
    ledger.transfer(k, a["id"], b["id"], 100)
    ledger.transfer(k, a["id"], b["id"], 100)  # replay
    with pool.connection() as conn:
        n = conn.execute(
            """SELECT COUNT(*) AS n FROM outbox_events o JOIN transfers t ON t.id = o.aggregate_id
               WHERE t.idempotency_key = %s""", (k,)
        ).fetchone()["n"]
    assert n == 1


# ---- Phase 4: split payments, segments, rule versions ------------------------
def test_split_payments_catches_rapid_burst_of_midsize_transfers():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(5):  # 5 x 9,000: velocity (25) alone is below the alert score
        ledger.transfer(key(), a["id"], b["id"], 900_000)
    assert alerts_for(a) == []
    ledger.transfer(key(), a["id"], b["id"], 900_000)  # 6th: total 54,000 >= 50,000 limit
    found = alerts_for(a)
    assert len(found) == 1 and rules(found[0]) == {"VELOCITY", "SPLIT_PAYMENTS"}
    assert found[0]["score"] == 60


def _payroll(segment: str) -> tuple[dict, list]:
    boss = ledger.create_account(f"payroll-{segment}", segment=segment)
    ledger.deposit(key(), boss["id"], 200 * T)
    staff = ledger.create_account("staff")
    ids = [ledger.transfer(key(), boss["id"], staff["id"], 6_000_000)["id"] for _ in range(15)]
    return boss, ids


def test_business_segment_has_its_own_thresholds():
    boss, _ = _payroll("business")
    assert alerts_for(boss) == []  # 15 x Rs 60,000 is ordinary for a payroll account
    personal, _ = _payroll("personal")
    assert len(alerts_for(personal)) > 0  # the same behaviour from a personal account is suspicious


def test_old_ruleset_can_still_be_replayed_for_comparison():
    boss, ids = _payroll("business")
    with pool.connection() as conn:
        v1 = aml.score_transfer(conn, ids[-1], aml.RULESETS["v1"])["score"]
        v2 = aml.score_transfer(conn, ids[-1], aml.RULESETS["v2"])["score"]
    assert v1 >= aml.ALERT_SCORE > v2


def test_alert_records_which_ruleset_raised_it():
    a, b = funded(10 * T), ledger.create_account("b")
    for _ in range(3):
        ledger.transfer(key(), a["id"], b["id"], T - 300_000)
    assert alerts_for(a)[0]["ruleset"] == aml.CURRENT
