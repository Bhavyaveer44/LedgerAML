"""Run a simulation and compare two rule versions on the SAME synthetic data.

    python -m sim.run --seed 42                 # v1 (Phase 2 rules) vs v2 (current)
    python -m sim.run --seed 42 --process       # also let the real worker create alerts in the DB
"""
import argparse
import json
import time

from app import aml
from app.db import pool

from .evaluate import drain, metrics, render_compare, score_alerts
from .generate import build_plan, execute


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--retail", type=int, default=150)
    ap.add_argument("--structuring", type=int, default=15)
    ap.add_argument("--mule-chains", type=int, default=10)
    ap.add_argument("--rapid-fire", type=int, default=10)
    ap.add_argument("--shell-chains", type=int, default=5)
    ap.add_argument("--a", default="v1", choices=aml.RULESETS)
    ap.add_argument("--b", default=aml.CURRENT, choices=aml.RULESETS)
    ap.add_argument("--process", action="store_true", help="run the worker so alerts appear in the DB")
    ap.add_argument("--json", help="write both metric sets to this file")
    a = ap.parse_args()

    pool.open()
    try:
        t0 = time.perf_counter()
        plan = build_plan(a.seed, a.days, retail=a.retail, structuring=a.structuring,
                          mule_chains=a.mule_chains, rapid_fire=a.rapid_fire, shell_chains=a.shell_chains)
        labels = execute(plan)
        t1 = time.perf_counter()
        ma = metrics(labels, score_alerts(labels, a.a))
        mb = metrics(labels, score_alerts(labels, a.b))
        print(render_compare(a.a, ma, a.b, mb))
        print(f"\n(seed {a.seed}: {len(labels)} transfers in {t1 - t0:.1f}s, scoring {time.perf_counter() - t1:.1f}s)")
        if a.process:
            print(f"worker processed {drain()} events; alerts are now in the DB (GET /alerts)")
        if a.json:
            with open(a.json, "w") as f:
                json.dump({a.a: ma, a.b: mb}, f, indent=2)
    finally:
        pool.close()


if __name__ == "__main__":
    main()
