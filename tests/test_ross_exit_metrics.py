import json

import pytest
from test_ross_impulse_exits import T, path, simulate, timedelta, trial

from src.strategies.ross_momentum.exit_metrics import metrics, summary


def score(pairs, rule="fixed_2R"):
    x = trial([(s, b, None) for s, b in pairs])
    p = metrics(x, simulate(x, path(x), rule))
    json.dumps(p, allow_nan=False)
    return p


def test_excursions_and_tighter_stop():
    r = score([(1, 98), (2, 111), (3, 104), (4, 180)], "trail_50")
    assert (r["mfe_r"], r["mae_r"], r["stop_overshoot_r"]) == (1.1, 0.2, 0.2)
    assert r["first_profit_s"] == r["peak_s"] == 2
    assert r["capture_ratio"] == pytest.approx(4 / 11)
    assert r["initial_stop_overshoot_r"] == 0
    assert r["post_10s"] is None


def test_exact_horizon_cutoff_and_gap():
    points = [(1, 85), (3, 95), (5, 100), (7, 110), (9, 105), (10, 101), (12, 220)]
    r = score(points)
    assert r["mae_r"] == 1.5 and r["mfe_r"] == 0
    assert r["capture_ratio"] is r["peak_s"] is r["first_profit_s"] is None
    assert r["post_10s"] == {
        "best_change_r": 2.5,
        "worst_change_r": 1,
        "return_to_entry_s": 4,
        "samples": 5,
    }
    assert score(points[:-1])["post_10s"] is None
    assert score(points[:1] + points[2:])["post_10s"] is None


def test_negative_capture_and_initial_cost():
    r = score([(1, 102), (2, 89)])
    assert r["capture_ratio"] == pytest.approx(-5.5)
    assert score([(1, 121)])["mae_r"] == 0.1


def test_summary_quality_and_order():
    a = score([(1, 85)])
    b = dict(score([(1, 120)]), entry=(T + timedelta(seconds=2)).isoformat())
    assert summary([b, a])["sequential_max_drawdown_r"] == 1.5
    assert summary([a, b])["observed_gross_expectancy_r"] == 0.25
    assert summary([a, dict(b, entry=a["entry"], symbol="Y")])["sequential_max_drawdown_r"] is None
    assert summary([score([(3, 88)])])["continuous_gross_expectancy_r"] is None
    assert summary([score([])])["censored"] == 1
    assert summary([])["sequential_max_drawdown_r"] is None
    with pytest.raises(ValueError):
        summary([a, a])


def test_invalid_receipt():
    x = trial([(1, 85, None)])
    y = simulate(x, path(x), "fixed_2R")
    with pytest.raises(ValueError):
        metrics(x, dict(y, age=2))
    with pytest.raises(ValueError):
        metrics(x, dict(y, gross_r=3))
