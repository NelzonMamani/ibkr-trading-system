from datetime import datetime, timezone, timedelta
import pytest
from src.strategies.ross_momentum.impulse_exits import RULES, simulate, path, forecast
from tools.ross.impulse_study import study

T = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)


def trial(points):
    return dict(
        ask=100,
        stop=90,
        spread=1,
        entry=T.isoformat(),
        symbol="X",
        phase="RTH",
        bars=[],
        bids=[((T + timedelta(seconds=t)).isoformat(), p, a) for t, p, a in points],
    )


def outcome(points, rule):
    r = trial(points)
    return simulate(r, path(r), rule)


@pytest.mark.parametrize("rule", RULES)
def test_never_masks_stop(rule):
    x = outcome([(1, 85, None), (2, 140, None)], rule)
    assert x["gross_r"] == -1.5 and x["age"] == 1
    assert x["stress_r"] == pytest.approx(-1.7)


def test_trail():
    bids = [(1, 112, None), (2, 106, None), (3, 85, None)]
    assert outcome(bids, "trail_50")["gross_r"] == 0.6
    assert outcome(bids, "trail_75")["gross_r"] == -1.5
    assert outcome(bids, "fixed_2R")["gross_r"] == -1.5
    assert outcome([(1, 116, None), (2, 108, None), (3, 102, None)], "step_lock")["stop"] == 107


def test_failed_launch_can_sacrifice_a_recovery():
    bids = [(15, 99, None), (20, 120, None)]
    assert outcome(bids, "failed_launch")["gross_r"] == -0.1
    assert outcome(bids, "fixed_2R")["gross_r"] == 2
    assert outcome([(1, 103, None)] + bids, "failed_launch")["gross_r"] == 2


def test_missing_and_stale():
    assert outcome([(119, 104, None)], "fixed_2R")["state"] == "CENSORED"
    assert outcome([(122.1, 104, None)], "fixed_2R")["state"] == "CENSORED"
    assert not outcome([(120, 104, None)], "fixed_2R")["continuous"]
    assert outcome([(1, 99, 105), (4, 99, 105)], "spread_shock")["state"] == "CENSORED"
    assert outcome([(1, 99, 105), (2, 99, 105)], "spread_shock")["reason"] == "spread_shock"
    assert outcome([(1, 99, 105), (2, 99, None), (3, 99, 105)], "spread_shock")["state"] == "CENSORED"


def test_no_lookahead():
    t = trial([(1, 99, None), (2, 98, None), (3, 102, None)])
    prefix = path(t)
    t["bids"].append(((T + timedelta(seconds=4)).isoformat(), 89, None))
    assert path(t)[:3] == prefix
    assert forecast(t, prefix) is None


def test_benchmark_and_pair_isolation():
    t = trial([(1, 120, None)])
    b = dict(t, symbol="SPY")
    result = study(dict(trials=[t, b], archives=1, excluded={}))
    assert not result["execution_allowed"]
    assert all(r["total"] == 1 for r in result["comparisons"])
    assert all(r["paired"] == 0 for r in result["comparisons"] if r["rule"] == "fixed_4R")
