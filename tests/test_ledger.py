import random
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import ledger


def key() -> str:
    return uuid.uuid4().hex


def funded(amount: int) -> dict:
    acct = ledger.create_account("test")
    ledger.deposit(key(), acct["id"], amount)
    return acct


def balance(acct) -> int:
    return ledger.get_account(acct["id"])["balance_minor"]


def test_transfer_moves_money():
    a, b = funded(10_000), ledger.create_account("b")
    ledger.transfer(key(), a["id"], b["id"], 2_500)
    assert balance(a) == 7_500 and balance(b) == 2_500
    assert ledger.check_invariants()["ok"]


def test_no_overdraft():
    a, b = funded(1_000), ledger.create_account("b")
    with pytest.raises(ledger.InsufficientFunds):
        ledger.transfer(key(), a["id"], b["id"], 1_001)
    assert balance(a) == 1_000 and balance(b) == 0


def test_idempotent_replay_and_conflict():
    a, b = funded(10_000), ledger.create_account("b")
    k = key()
    first = ledger.transfer(k, a["id"], b["id"], 100)
    again = ledger.transfer(k, a["id"], b["id"], 100)
    assert again["replayed"] and again["id"] == first["id"]
    assert balance(a) == 9_900  # moved once, not twice
    with pytest.raises(ledger.IdempotencyConflict):
        ledger.transfer(k, a["id"], b["id"], 999)


def test_unknown_account_and_bad_input():
    a = funded(100)
    with pytest.raises(ledger.AccountNotFound):
        ledger.transfer(key(), a["id"], uuid.uuid4(), 10)
    with pytest.raises(ledger.InvalidTransfer):
        ledger.transfer(key(), a["id"], a["id"], 10)
    with pytest.raises(ledger.InvalidTransfer):
        ledger.transfer(key(), a["id"], ledger.create_account("x")["id"], 0)


def test_concurrent_transfers_conserve_money():
    """Random transfers in BOTH directions, in parallel: no deadlock, no lost money."""
    accts = [funded(50_000) for _ in range(3)]
    total = sum(balance(a) for a in accts)

    def worker(_):
        src, dst = random.sample(accts, 2)
        try:
            ledger.transfer(key(), src["id"], dst["id"], random.randint(1, 5_000))
        except ledger.InsufficientFunds:
            pass

    with ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(worker, range(300)))  # re-raises any unexpected error (e.g. deadlock)

    balances = [balance(a) for a in accts]
    assert sum(balances) == total  # money conserved
    assert all(b >= 0 for b in balances)  # nobody overdrawn
    assert ledger.check_invariants()["ok"]  # entries == balances


def test_concurrent_same_idempotency_key_moves_money_once():
    a, b = funded(10_000), ledger.create_account("b")
    k = key()

    def worker(_):
        return ledger.transfer(k, a["id"], b["id"], 700)

    with ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(worker, range(20)))

    assert sum(not r["replayed"] for r in results) == 1  # exactly one real transfer
    assert len({r["id"] for r in results}) == 1
    assert balance(a) == 9_300 and balance(b) == 700
