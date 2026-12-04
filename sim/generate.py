"""Synthetic bank activity with labelled suspicious scenarios (ground truth).

Everything is fake. Amounts are paise. Time is simulated by injecting timestamps into
ledger.transfer(), so two weeks of activity run in seconds.
"""
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app import ledger

R = 100  # paise per rupee

# scenario types that are really suspicious (the labels we try to catch)
SUSPICIOUS = {"STRUCTURING", "MULE_CHAIN", "RAPID_FIRE", "SHELL_CHAIN"}


@dataclass
class Event:
    ts: datetime
    src: UUID
    dst: UUID
    amount: int
    scenario: str          # e.g. "retail", "payroll", "STRUCTURING"
    group: str | None = None  # which scenario instance (for scenario-level recall)

    @property
    def suspicious(self) -> bool:
        return self.scenario in SUSPICIOUS


@dataclass
class Plan:
    seed: int
    events: list[Event]
    start: datetime


def _acct(name: str, segment: str = "personal") -> UUID:
    return ledger.create_account(name, segment=segment)["id"]


def build_plan(
    seed: int = 42, days: int = 14, retail: int = 150, merchants: int = 8,
    employers: int = 3, rent_pools: int = 5,
    structuring: int = 15, mule_chains: int = 10, rapid_fire: int = 10, shell_chains: int = 5,
) -> Plan:
    rng = random.Random(seed)
    end = datetime.now(timezone.utc) - timedelta(minutes=5)
    start = end - timedelta(days=days)
    ev: list[Event] = []

    def when(day_from: float = 1.0) -> datetime:
        """Random moment between day `day_from` after start and the end."""
        span = (end - start).total_seconds() - day_from * 86400
        return start + timedelta(days=day_from, seconds=rng.uniform(0, max(span, 1)))

    def fund(acct: UUID, rupees: int) -> None:
        ev.append(Event(start, ledger.TREASURY_ID, acct, rupees * R, "funding"))

    # ---- normal population -------------------------------------------------
    people = [_acct(f"retail-{i}") for i in range(retail)]
    shops = [_acct(f"merchant-{i}", "business") for i in range(merchants)]
    for a in people:
        fund(a, 300_000)
    for a in shops:
        fund(a, 100_000)
    for a in people:  # everyday payments: mostly small, occasionally bigger (rent, EMI)
        for _ in range(rng.randint(2, 6) * max(days // 7, 1)):
            dst = rng.choice([x for x in people + shops if x != a])
            rupees = rng.randint(5_000, 25_000) if rng.random() < 0.08 else rng.randint(100, 5_000)
            ev.append(Event(when(), a, dst, rupees * R, "retail"))

    for e in range(employers):  # payroll runs: one account pays many people at once
        boss = _acct(f"employer-{e}", "business")
        fund(boss, 5_000_000)
        for payday in (2, min(9, days - 1)):
            t0 = start + timedelta(days=payday, hours=10)
            for k, emp in enumerate(rng.sample(people, 15)):
                ev.append(Event(t0 + timedelta(minutes=k), boss, emp, rng.randint(30_000, 70_000) * R, "payroll"))

    for p in range(rent_pools):  # friends pool rent, one of them pays the landlord
        friends = [_acct(f"rent-friend-{p}-{i}") for i in range(4)]
        pooler, landlord = _acct(f"rent-pooler-{p}"), _acct(f"landlord-{p}")
        for f in friends:
            fund(f, 100_000)
        fund(pooler, 100_000)
        t0 = when(2)
        for k, f in enumerate(friends):
            ev.append(Event(t0 + timedelta(minutes=2 * k), f, pooler, 15_000 * R, "rent_pool"))
        ev.append(Event(t0 + timedelta(minutes=12), pooler, landlord, 60_000 * R, "rent_pool"))

    # ---- suspicious scenarios (ground truth) -------------------------------
    for i in range(structuring):  # several transfers just under the reporting limit
        a = _acct(f"struct-{i}")
        fund(a, 1_000_000)
        t0 = when(2)
        for k in range(rng.randint(3, 6)):
            ev.append(Event(t0 + timedelta(hours=3 * k), a, rng.choice(people),
                            rng.randint(45_500, 49_900) * R, "STRUCTURING", f"struct-{i}"))

    for i in range(mule_chains):  # money in, almost all straight out minutes later
        src, mule, final = _acct(f"mule-src-{i}"), _acct(f"mule-{i}"), _acct(f"mule-final-{i}")
        fund(src, 1_000_000)
        fund(mule, 10_000)
        amt = rng.randint(80_000, 150_000) * R
        t0 = when(2)
        ev.append(Event(t0, src, mule, amt, "MULE_CHAIN", f"mule-{i}"))
        ev.append(Event(t0 + timedelta(minutes=rng.randint(3, 10)), mule, final,
                        int(amt * rng.uniform(0.95, 0.98)), "MULE_CHAIN", f"mule-{i}"))

    for i in range(rapid_fire):  # many mid-size transfers in a few hours (a known gap)
        a = _acct(f"rapid-{i}")
        fund(a, 1_000_000)
        t0 = when(2)
        for k in range(rng.randint(8, 10)):
            ev.append(Event(t0 + timedelta(minutes=rng.randint(0, 180)), a, rng.choice(people),
                            rng.randint(7_000, 9_500) * R, "RAPID_FIRE", f"rapid-{i}"))

    # Added after the others so the earlier random draws are unchanged.
    for i in range(shell_chains):  # a BUSINESS account used as a pass-through for big money
        src, shell, final = _acct(f"shell-src-{i}"), _acct(f"shell-{i}", "business"), _acct(f"shell-final-{i}")
        fund(src, 2_000_000)
        fund(shell, 10_000)
        amt = rng.randint(600_000, 900_000) * R
        t0 = when(2)
        ev.append(Event(t0, src, shell, amt, "SHELL_CHAIN", f"shell-{i}"))
        ev.append(Event(t0 + timedelta(minutes=rng.randint(3, 10)), shell, final,
                        int(amt * rng.uniform(0.95, 0.98)), "SHELL_CHAIN", f"shell-{i}"))

    ev.sort(key=lambda e: e.ts)
    return Plan(seed, ev, start)


def execute(plan: Plan) -> dict[UUID, Event]:
    """Run the plan through the REAL ledger in time order. Returns transfer_id -> event."""
    labels: dict[UUID, Event] = {}
    run = uuid.uuid4().hex[:8]
    for i, e in enumerate(plan.events):
        res = ledger.transfer(f"sim-{run}-{i}", e.src, e.dst, e.amount, at=e.ts)
        labels[res["id"]] = e
    return labels
