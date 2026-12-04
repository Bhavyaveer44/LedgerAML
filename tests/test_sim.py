from sim.evaluate import drain, evaluate, metrics, score_alerts
from sim.generate import build_plan, execute

SMALL = dict(days=7, retail=30, merchants=3, employers=1, rent_pools=1,
             structuring=5, mule_chains=5, rapid_fire=3, shell_chains=3)


def test_plan_is_deterministic_for_a_seed():
    a, b = build_plan(7, **SMALL), build_plan(7, **SMALL)
    shape = lambda p: [(e.scenario, e.amount) for e in p.events]
    assert shape(a) == shape(b)


def test_current_rules_catch_the_scenarios_the_worker_sees():
    labels = execute(build_plan(7, **SMALL))
    drain()
    by = evaluate(labels)["scenario_recall_by_type"]
    for kind in ("STRUCTURING", "MULE_CHAIN", "RAPID_FIRE", "SHELL_CHAIN"):
        assert by[kind]["recall"] == 1.0, kind


def test_v2_beats_v1_on_the_same_data():
    labels = execute(build_plan(11, **SMALL))
    m1 = metrics(labels, score_alerts(labels, "v1"))
    m2 = metrics(labels, score_alerts(labels, "v2"))
    assert m2["scenario_recall_overall"] > m1["scenario_recall_overall"]
    assert m2["alert_precision"] > m1["alert_precision"]
    assert m2["false_alerts"] < m1["false_alerts"]
