"""Concurrency benchmark: parallel random transfers, then verify nothing drifted.

    python -m sim.bench --threads 16 --seconds 10 --accounts 50
Try --accounts 2 to see row-lock contention slow things down.
"""
import argparse
import random
import statistics
import threading
import time
import uuid

from app import ledger
from app.db import pool


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--accounts", type=int, default=50)
    a = ap.parse_args()

    pool.open()
    try:
        accts = [ledger.create_account(f"bench-{i}")["id"] for i in range(a.accounts)]
        for x in accts:
            ledger.deposit(uuid.uuid4().hex, x, 10**10)
        deadline = time.perf_counter() + a.seconds
        lat: list[float] = []
        rejected = errors = 0
        lock = threading.Lock()

        def worker() -> None:
            nonlocal rejected, errors
            mine, rej, err = [], 0, 0
            while time.perf_counter() < deadline:
                src, dst = random.sample(accts, 2)
                t0 = time.perf_counter()
                try:
                    ledger.transfer(uuid.uuid4().hex, src, dst, random.randint(1, 10_000))
                    mine.append(time.perf_counter() - t0)
                except ledger.InsufficientFunds:
                    rej += 1
                except Exception:  # e.g. a deadlock: must stay at zero
                    err += 1
            with lock:
                lat.extend(mine)
                rejected += rej
                errors += err

        threads = [threading.Thread(target=worker) for _ in range(a.threads)]
        t_start = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.perf_counter() - t_start

        ms = sorted(x * 1000 for x in lat)
        q = lambda p: ms[min(len(ms) - 1, int(p * len(ms)))]
        inv = ledger.check_invariants()
        print(f"threads={a.threads} accounts={a.accounts} duration={elapsed:.1f}s")
        print(f"transfers committed : {len(lat)}  ({len(lat) / elapsed:.0f}/s)")
        print(f"latency ms          : p50={q(0.50):.1f}  p95={q(0.95):.1f}  p99={q(0.99):.1f}  mean={statistics.mean(ms):.1f}")
        print(f"errors (deadlocks)  : {errors}")
        print(f"invariants          : entries_sum={inv['entries_sum']} drifted_accounts={inv['drifted_accounts']} ok={inv['ok']}")
    finally:
        pool.close()


if __name__ == "__main__":
    main()
