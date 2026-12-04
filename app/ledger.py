"""All money rules live here: no HTTP, just business logic + SQL."""
from datetime import datetime
from uuid import UUID

from psycopg import errors

from .db import pool

TREASURY_ID = UUID("00000000-0000-0000-0000-000000000001")


class LedgerError(Exception):
    status_code = 400
    code = "ledger_error"


class InvalidTransfer(LedgerError):
    status_code, code = 422, "invalid_transfer"


class AccountNotFound(LedgerError):
    status_code, code = 404, "account_not_found"


class CurrencyMismatch(LedgerError):
    status_code, code = 422, "currency_mismatch"


class InsufficientFunds(LedgerError):
    status_code, code = 422, "insufficient_funds"


class IdempotencyConflict(LedgerError):
    status_code, code = 409, "idempotency_conflict"


def create_account(owner_name: str, currency: str = "INR", segment: str = "personal") -> dict:
    with pool.connection() as conn:
        return conn.execute(
            """INSERT INTO accounts (owner_name, currency, segment) VALUES (%s, %s, %s)
               RETURNING id, owner_name, currency, segment, balance_minor, created_at""",
            (owner_name, currency, segment),
        ).fetchone()


def get_account(account_id: UUID) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT id, owner_name, currency, segment, balance_minor, created_at
               FROM accounts WHERE id = %s""",
            (account_id,),
        ).fetchone()
    if row is None:
        raise AccountNotFound(f"account {account_id} not found")
    return row


def transfer(
    idempotency_key: str, from_id: UUID, to_id: UUID, amount: int, *, at: datetime | None = None
) -> dict:
    """`at` lets the simulator inject a clock; the HTTP API never passes it (DB now() is used)."""
    if amount <= 0:
        raise InvalidTransfer("amount must be positive")
    if from_id == to_id:
        raise InvalidTransfer("cannot transfer to the same account")

    # `with pool.connection()` = ONE database transaction: commits if the block
    # finishes, rolls back everything if any exception escapes.
    with pool.connection() as conn:
        # 1. Lock both accounts, always in id order. The lock stops two transfers
        #    from reading the same balance and both spending it; the fixed order
        #    stops A->B and B->A from waiting on each other forever (deadlock).
        rows = conn.execute(
            """SELECT id, currency, balance_minor, allow_negative
               FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE""",
            ([from_id, to_id],),
        ).fetchall()
        accts = {r["id"]: r for r in rows}
        if len(accts) != 2:
            raise AccountNotFound("source or destination account not found")
        src, dst = accts[from_id], accts[to_id]
        if src["currency"] != dst["currency"]:
            raise CurrencyMismatch("cross-currency transfers are not supported")

        # 2. Claim the idempotency key. If it already exists, DO NOTHING.
        created = conn.execute(
            """INSERT INTO transfers (idempotency_key, from_account, to_account, amount_minor, created_at)
               VALUES (%s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
               ON CONFLICT (idempotency_key) DO NOTHING
               RETURNING id, from_account, to_account, amount_minor, created_at""",
            (idempotency_key, from_id, to_id, amount, at),
        ).fetchone()

        if created is None:  # same key seen before -> replay, never move money twice
            old = conn.execute(
                """SELECT id, from_account, to_account, amount_minor, created_at
                   FROM transfers WHERE idempotency_key = %s""",
                (idempotency_key,),
            ).fetchone()
            if (old["from_account"], old["to_account"], old["amount_minor"]) != (
                from_id, to_id, amount,
            ):
                raise IdempotencyConflict("key was already used for a different request")
            return {**old, "replayed": True}

        # 3. Business rule (the DB CHECK constraint is the backstop).
        if not src["allow_negative"] and src["balance_minor"] < amount:
            raise InsufficientFunds("insufficient funds")

        # 4. Move the money: two balance updates + two ledger entries, same transaction.
        try:
            conn.execute(
                "UPDATE accounts SET balance_minor = balance_minor - %s WHERE id = %s",
                (amount, from_id),
            )
            conn.execute(
                "UPDATE accounts SET balance_minor = balance_minor + %s WHERE id = %s",
                (amount, to_id),
            )
        except errors.CheckViolation as e:
            raise InsufficientFunds("insufficient funds") from e
        conn.execute(
            """INSERT INTO ledger_entries (transfer_id, account_id, amount_minor, created_at)
               VALUES (%s, %s, %s, COALESCE(%s::timestamptz, now())),
                      (%s, %s, %s, COALESCE(%s::timestamptz, now()))""",
            (created["id"], from_id, -amount, at, created["id"], to_id, amount, at),
        )
        # 5. Outbox: tell the rest of the system "a transfer happened" in the SAME
        #    transaction. The event exists if and only if the money moved.
        conn.execute(
            "INSERT INTO outbox_events (event_type, aggregate_id) VALUES ('transfer.created', %s)",
            (created["id"],),
        )
        return {**created, "replayed": False}


def deposit(
    idempotency_key: str, account_id: UUID, amount: int, *, at: datetime | None = None
) -> dict:
    """A deposit is just a transfer out of the treasury account."""
    return transfer(idempotency_key, TREASURY_ID, account_id, amount, at=at)


def check_invariants() -> dict:
    """The two promises of a ledger, checked in one statement (one snapshot)."""
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT
                 (SELECT COALESCE(SUM(amount_minor), 0)::bigint FROM ledger_entries) AS entries_sum,
                 (SELECT COUNT(*) FROM accounts a
                   WHERE a.balance_minor <> COALESCE(
                     (SELECT SUM(e.amount_minor) FROM ledger_entries e
                       WHERE e.account_id = a.id), 0)) AS drifted_accounts"""
        ).fetchone()
    return {
        "entries_sum": row["entries_sum"],
        "drifted_accounts": row["drifted_accounts"],
        "ok": row["entries_sum"] == 0 and row["drifted_accounts"] == 0,
    }
