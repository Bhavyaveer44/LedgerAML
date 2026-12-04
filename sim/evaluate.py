"""Compare what the AML rules flagged against the generator's ground truth."""
from collections import Counter, defaultdict
from uuid import UUID

from app import aml
from app.db import pool

from .generate import SUSPICIOUS, Event


def drain() -> int:
    total = 0
    while n := aml.process_batch(1000):
        total += n
    return total


def score_alerts(labels: dict[UUID, Event], ruleset: str) -> list[dict]:
    """Read-only: which transfers WOULD raise an alert under `ruleset`? (nothing is written)"""
    rs = aml.RULESETS[ruleset]
    out = []
    with pool.connection() as conn:
        for tid in labels:
            res = aml.score_transfer(conn, tid, rs)
            if res and res["score"] >= aml.ALERT_SCORE:
                out.append({"transfer_id": tid, "account_id": res["account_id"], "score": res["score"]})
    return out


def metrics(labels: dict[UUID, Event], alerts: list[dict]) -> dict:
    tp = [a for a in alerts if labels[a["transfer_id"]].suspicious]
    fp = [a for a in alerts if not labels[a["transfer_id"]].suspicious]
    normal_count = sum(1 for e in labels.values() if not e.suspicious)

    # scenario-level recall: was at least one transfer of the scenario flagged?
    groups: dict[str, str] = {e.group: e.scenario for e in labels.values() if e.suspicious}
    flagged_groups = {labels[a["transfer_id"]].group for a in tp}
    by_type = {}
    for kind in sorted(SUSPICIOUS):
        total = sum(1 for k in groups.values() if k == kind)
        hit = sum(1 for g, k in groups.items() if k == kind and g in flagged_groups)
        by_type[kind] = {"scenarios": total, "detected": hit, "recall": (hit / total) if total else None}

    accounts = defaultdict(lambda: {"tp": 0, "fp": 0})
    for a in alerts:
        accounts[a["account_id"]]["tp" if labels[a["transfer_id"]].suspicious else "fp"] += 1

    return {
        "transfers": len(labels),
        "normal_transfers": normal_count,
        "alerts": len(alerts),
        "true_alerts": len(tp),
        "false_alerts": len(fp),
        "alert_precision": (len(tp) / len(alerts)) if alerts else None,
        "false_alerts_per_1000_normal": round(1000 * len(fp) / normal_count, 2) if normal_count else None,
        "scenario_recall_overall": (len(flagged_groups) / len(groups)) if groups else None,
        "scenario_recall_by_type": by_type,
        "flagged_accounts": len(accounts),
        "flagged_accounts_with_no_real_scenario": sum(1 for v in accounts.values() if v["tp"] == 0),
        "false_alert_sources": dict(Counter(labels[a["transfer_id"]].scenario for a in fp)),
    }


def evaluate(labels: dict[UUID, Event]) -> dict:
    """Metrics for the alerts the real worker stored in the database."""
    with pool.connection() as conn:
        alerts = conn.execute(
            "SELECT id, transfer_id, account_id, score FROM alerts WHERE transfer_id = ANY(%s)",
            (list(labels),),
        ).fetchall()
    return metrics(labels, alerts)


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render_compare(a_name: str, a: dict, b_name: str, b: dict) -> str:
    rows = [
        ("transfers simulated", f"{a['transfers']}", f"{b['transfers']}"),
        ("alerts raised", f"{a['alerts']}", f"{b['alerts']}"),
        ("  real / false", f"{a['true_alerts']} / {a['false_alerts']}", f"{b['true_alerts']} / {b['false_alerts']}"),
        ("alert precision", pct(a["alert_precision"]), pct(b["alert_precision"])),
        ("false alerts / 1000 normal", str(a["false_alerts_per_1000_normal"]), str(b["false_alerts_per_1000_normal"])),
        ("scenario recall (overall)", pct(a["scenario_recall_overall"]), pct(b["scenario_recall_overall"])),
    ]
    for kind in a["scenario_recall_by_type"]:
        x, y = a["scenario_recall_by_type"][kind], b["scenario_recall_by_type"][kind]
        rows.append((f"  {kind}", f"{x['detected']}/{x['scenarios']}", f"{y['detected']}/{y['scenarios']}"))
    rows.append(("accounts flagged", str(a["flagged_accounts"]), str(b["flagged_accounts"])))
    rows.append(("  with no real scenario", str(a["flagged_accounts_with_no_real_scenario"]),
                 str(b["flagged_accounts_with_no_real_scenario"])))
    w = max(len(r[0]) for r in rows)
    out = [f"{'':<{w}}  {a_name:>10}  {b_name:>10}"]
    out += [f"{r[0]:<{w}}  {r[1]:>10}  {r[2]:>10}" for r in rows]
    out.append("")
    out.append(f"false alerts came from ({a_name}): {a['false_alert_sources'] or 'none'}")
    out.append(f"false alerts came from ({b_name}): {b['false_alert_sources'] or 'none'}")
    return "\n".join(out)
