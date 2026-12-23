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


def test_chart_history_requires_clean_adjacent_rotation():
    from tools.ross.impulse_study import chart_tail
    iso = lambda n: (T + timedelta(seconds=n)).isoformat()
    meta = dict(run="run", connection_epoch=5, ny_date="2026-12-22", phase="RTH",
                collector_build="7.6-pulse", source_sha256="source", execution_allowed=False,
                quote_events_dropped=0, capture_start_utc=iso(-900), capture_end_utc=iso(0),
                end_reason="ROTATE")
    row = dict(kind="TRADES_5S", request_id=8, symbol="XYZ", con_id=1, received_utc=iso(-4),
               connection_epoch=5, execution_allowed=False, start=str(int(T.timestamp()) - 10))
    new = dict(meta, capture_start_utc=iso(0), capture_end_utc=iso(900))
    for change, journal, accepted in [
            ({}, [], True), (dict(run="other"), [], False), (dict(connection_epoch=6), [], False),
            (dict(quote_events_dropped=1), [], False), (dict(capture_start_utc=iso(2)), [], False),
            ({}, [dict(row, kind="CANCEL", received_utc=iso(.2))], False),
            ({}, [dict(row, kind="CANCEL", received_utc=iso(2))], True),
            ({}, [dict(row, request_id=9, received_utc=iso(.2))], False)]:
        previous = {}
        chart_tail(meta, [row], previous, {})
        trial = dict(bars=[], entry=iso(1))
        chart_tail(dict(new, **change), journal, previous, {("XYZ", 1): trial})
        assert trial["bars"] == ([row] if accepted else [])


def test_spread_aware_profit_lock_requires_observable_liquidity():
    for offer, expected in [(111, .1), (None, -1.0), (116, -1.0)]:
        mark = outcome([(1, 110, offer), (2, 101, None), (3, 90, None)], "spread_aware_lock")
        assert mark["gross_r"] == expected
    assert outcome([(1, 89, 90)], "spread_aware_lock")["reason"] == "STOP"
