from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.breakout import BREAKOUT_METHODS, detect_breakout


def breakout_fixture(method, side="LONG"):
    """Build a repeated horizontal shelf or a sloping channel plus its trigger."""
    first = datetime(2026, 12, 9, 14, 30, tzinfo=timezone.utc)
    slope = {"TREND_CHANNEL_ACCELERATION": .03, "COUNTERTREND_CHANNEL_BREAK": -.03}.get(method, 0)
    formation = [
        (-.45, -.25, -1.0, -.75),
        (-.75, -.25, -.8, -.4),
        (-.4, 0, -.55, -.2),
        (-.2, -.09, -.65, -.55),
    ] * 4
    trigger = [(-.08, .10, -.10, .08, 1800)]
    if method == "ABC_MEASURED_MOVE_CONTINUATION":
        trigger = [(-.55, -.35, -.95, -.45, 1000),
                   (-.45, .02, -.48, -.01, 1500),
                   (-.01, .005, -.31, -.23, 1000),
                   (-.22, .12, -.24, .08, 1700)]
    if method == "EXPANDING_RANGE_BREAK":
        trigger = [(-.40, .40, -.90, .14, 2400)]
    if method == "BREAKOUT_RETEST":
        trigger.append((.04, .13, -.025, .09, 1000))
    if method == "BREAK_AND_HOLD":
        trigger.append((.06, .20, .04, .16, 1100))
    if method == "INTRADAY_BREAKAWAY_GAP_HOLD":
        trigger = [(.06, .14, .04, .12, 1800), (.12, .22, .08, .18, 1100)]
    if method == "BOUNDARY_PRESSURE_BREAK":
        trigger = [(-.14, -.04, -.30, -.10, 800),
                   (-.10, -.02, -.22, -.08, 910),
                   (-.08, 0, -.15, -.04, 1000)] + trigger
    bars, bounds = [], []
    for i, (o, h, l, c, volume) in enumerate([(*row, 1000) for row in formation] + trigger):
        upper = 10 + i * slope
        lo, hi = upper - 1, upper
        o, h, l, c = o + upper, h + upper, l + upper, c + upper
        if side == "SHORT":
            o, h, l, c = 20-o, 20-l, 20-h, 20-c
            lo, hi = 20-hi, 20-lo
        bounds.append((lo, hi))
        bars.append(Candle(o,h,l,c,volume,first + timedelta(minutes=i)))
    return bars, bounds


@pytest.mark.parametrize("method", sorted(BREAKOUT_METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_directional_entry_and_structural_risk(method, side):
    bars, bounds = breakout_fixture(method, side)
    trigger, stop, target = detect_breakout(method, side, bars, bounds)
    close = bars[-1].close
    if side == "LONG":
        assert stop <= trigger < close < target
    else:
        assert stop >= trigger > close > target
    assert detect_breakout(method, "LONG" if side == "SHORT" else "SHORT", bars, bounds) is None


@pytest.mark.parametrize("method", sorted(BREAKOUT_METHODS))
def test_requires_close_confirming_the_break(method):
    bars, bounds = breakout_fixture(method)
    offset = -2 if method in ("BREAK_AND_HOLD", "BREAKOUT_RETEST", "INTRADAY_BREAKAWAY_GAP_HOLD") else -1
    bars[offset] = replace(bars[offset], close=bounds[offset][1])
    assert detect_breakout(method, "LONG", bars, bounds) is None


def test_retest_and_hold_require_distinct_price_paths():
    bars, bounds = breakout_fixture("BREAKOUT_RETEST")
    bars[-1] = replace(bars[-1], low=bounds[-1][1]-.25)
    assert detect_breakout("BREAKOUT_RETEST", "LONG", bars, bounds) is None
    bars, bounds = breakout_fixture("BREAK_AND_HOLD")
    bars[-1] = replace(bars[-1], low=bounds[-1][1]-.01)
    assert detect_breakout("BREAK_AND_HOLD", "LONG", bars, bounds) is None


def test_expansion_requires_participation_and_pressure_requires_tightening():
    bars, bounds = breakout_fixture("EXPANDING_RANGE_BREAK")
    bars[-1] = replace(bars[-1], volume=1000)
    assert detect_breakout("EXPANDING_RANGE_BREAK", "LONG", bars, bounds) is None
    bars, bounds = breakout_fixture("BOUNDARY_PRESSURE_BREAK")
    bars[-2] = replace(bars[-2], low=bars[-4].low)
    assert detect_breakout("BOUNDARY_PRESSURE_BREAK", "LONG", bars, bounds) is None


def test_trend_specific_breakouts_require_directional_channel_slope():
    bars, bounds = breakout_fixture("DIRECT_CHANNEL_BREAK")
    for mode in ("TREND_CHANNEL_ACCELERATION", "COUNTERTREND_CHANNEL_BREAK"):
        assert detect_breakout(mode, "LONG", bars, bounds) is None


def test_breakaway_gap_requires_real_gap_and_volume():
    bars, bounds = breakout_fixture("INTRADAY_BREAKAWAY_GAP_HOLD")
    bars[-2] = replace(bars[-2], low=bounds[-2][1])
    assert detect_breakout("INTRADAY_BREAKAWAY_GAP_HOLD", "LONG", bars, bounds) is None
    bars, bounds = breakout_fixture("INTRADAY_BREAKAWAY_GAP_HOLD")
    bars[-2] = replace(bars[-2], volume=1000)
    assert detect_breakout("INTRADAY_BREAKAWAY_GAP_HOLD", "LONG", bars, bounds) is None

@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_measured_move_projects_first_leg_from_its_retracement(side):
    method = "ABC_MEASURED_MOVE_CONTINUATION"
    bars, bounds = breakout_fixture(method, side)
    trigger, stop, target = detect_breakout(method, side, bars, bounds)
    if side == "LONG":
        assert (trigger, stop, target) == pytest.approx((10.02, 9.69, 9.69 + (10.02-9.05)))
        bars[-1] = replace(bars[-1], low=9.68)
    else:
        assert (trigger, stop, target) == pytest.approx((9.98, 10.31, 10.31 - (10.95-9.98)))
        bars[-1] = replace(bars[-1], high=10.32)
    assert detect_breakout(method, side, bars, bounds) is None
