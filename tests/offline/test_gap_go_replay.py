from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from gap_go_replay import Bar, Grid, NY, STEP, replay

OPEN = datetime(2026, 12, 14, 9, 30, tzinfo=NY)
GRID = Grid(42, OPEN, OPEN + timedelta(hours=1), D(".01"), "fixture-grid")
BASE = Bar(OPEN, 42, "fixture", *map(D, ("9.99", "9.99", "9.98", "9.99")))
PRE = tuple(replace(BASE, start=OPEN-i*STEP) for i in range(1980, 0, -1))
PRE = (replace(PRE[0], high=D("10")),) + PRE[1:]
BREAK = Bar(OPEN, 42, "fixture", *map(D, ("10", "10.04", "10", "10.02")))


def run(*tail, pre=PRE, grids=(GRID,), now=None):
    return replay(pre + tail, grids, security=42, source="fixture",
                  as_of=now or OPEN + len(tail)*STEP)


def test_first_cross_freezes_early_high():
    result = run(BREAK)
    assert (result.outcome, result.pmh, result.stop, result.cross_end) == (
        "CROSSED", D("10"), D("9.99"), OPEN+STEP)


def test_touch_hold_and_terminal_failure():
    touch = replace(BREAK, close=D("10"))
    assert run(touch).outcome == "NO_CROSS"
    later = replace(BREAK, start=OPEN+STEP)
    assert run(touch, later).cross_end == OPEN+2*STEP
    assert run(BREAK, later).outcome == "CROSSED"
    assert run(BREAK, replace(later, close=D("10")),
               replace(BREAK, start=OPEN+2*STEP)).outcome == "INVALIDATED"
    assert run(BREAK, replace(later, low=D("9.99"))).outcome == "STOP_TOUCHED"
    fine = (replace(GRID, increment=D(".001")),)
    assert run(BREAK, replace(later, low=D("9.995")), grids=fine).outcome == "CROSSED"


def test_exact_percentage_no_rounding():
    pre = (replace(PRE[0], high=D("12.50")),) + PRE[1:]
    bar = replace(BREAK, open=D("12.5"), low=D("12.5"), high=D("12.6"), close=D("12.55"))
    with pytest.raises(ValueError, match="off-grid"):
        run(bar, pre=pre)
    assert run(bar, pre=pre, grids=(replace(GRID, increment=D(".0001")),)).stop == D("12.4875")


@pytest.mark.parametrize("grids", [(), (GRID, GRID), (replace(GRID, security=43),),
    (replace(GRID, end=OPEN),), (replace(GRID, increment=D("NaN")),)])
def test_tick_rejections(grids):
    with pytest.raises(ValueError, match="tick"):
        run(BREAK, grids=grids)


@pytest.mark.parametrize("change", [dict(low=D("9.99")), dict(close=D("10.015")),
    dict(source="other"), dict(start=OPEN-STEP), dict(duration=STEP*6),
    dict(security=43), dict(high=D("10.01")), dict(close=D("NaN"))])
def test_bad_confirmation(change):
    with pytest.raises(ValueError):
        run(replace(BREAK, **change))


@pytest.mark.parametrize("pre", [PRE[1:], PRE[:-1]+PRE[-2:-1], PRE[-50:]])
def test_missing_or_duplicate_history(pre):
    with pytest.raises(ValueError):
        run(BREAK, pre=pre)


@pytest.mark.parametrize("now", [OPEN, OPEN+STEP*2, OPEN+timedelta(hours=3)])
def test_forming_stale_or_late(now):
    with pytest.raises(ValueError):
        run(BREAK, now=now)


def test_summer_utc_and_penny_floor():
    from datetime import timezone
    opening = OPEN.replace(month=7).astimezone(timezone.utc)
    assert opening.hour == 13
    base = Bar(opening, 42, "fixture", *map(D, ("5", "5", "5", "5")))
    pre = tuple(replace(base, start=opening-i*STEP) for i in range(1980, 0, -1))
    grid = replace(GRID, start=opening, end=opening+STEP*3)
    bar = replace(base, high=D("5.02"), close=D("5.01"))
    result = run(bar, pre=pre, grids=(grid,), now=opening+STEP)
    assert result.outcome == "CROSSED" and result.stop == D("4.99")


def test_ambient_decimal_precision_cannot_round_stop_into_acceptance():
    from decimal import localcontext
    pre = (replace(PRE[0], high=D("12.50")),) + PRE[1:]
    bar = replace(BREAK, open=D("12.5"), low=D("12.5"), high=D("12.6"), close=D("12.55"))
    with localcontext() as ctx:
        ctx.prec = 4
        with pytest.raises(ValueError, match="off-grid"):
            run(bar, pre=pre)
        grid = replace(GRID, increment=D(".0001"))
        assert run(bar, pre=pre, grids=(grid,)).stop == D("12.4875")


@pytest.mark.parametrize("change", [dict(start=None), dict(end="unknown")])
def test_malformed_grid_clock(change):
    with pytest.raises(ValueError, match="tick"):
        run(BREAK, grids=(replace(GRID, **change),))


def test_malformed_observation_clock():
    with pytest.raises(ValueError, match="clock"):
        run(BREAK, now="unknown")


def test_complete_minute_reference_requires_matching_ten_second_witnesses():
    minutes = tuple(replace(b, duration=6*STEP) for b in PRE[::6])
    assert run(BREAK, pre=minutes+PRE[-6:]) == run(BREAK)
    with pytest.raises(ValueError, match="incomplete"):
        run(BREAK, pre=minutes)
    conflict = minutes[:-1] + (replace(minutes[-1], high=D("10.03")),)
    with pytest.raises(ValueError, match="conflicting"):
        run(BREAK, pre=conflict+PRE[-6:])


def test_penny_grid_sensitivity_above_ten_dollars():
    """Exhaustive arithmetic diagnostic only. This is not a market sample."""
    from src.setup_engine.setup_families.ross_families import GapGoPattern

    admissible = []
    for cents in range(1001, 2001):
        pmh = D(cents) / 100
        try:
            GapGoPattern._offline_pmh_measurement(pmh, D(".01"), pmh, ())
        except ValueError as exc:
            assert str(exc) == "off-grid reference or stop"
        else:
            admissible.append(pmh)
    assert admissible == [D("20")]
