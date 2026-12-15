"""Five-minute replay context is optional and uses closed bars only."""
from dataclasses import replace
from datetime import timedelta

import pytest

from test_ross_contextual_selection import NOW, ROW, NEWS, Candle, snapshot
from src.strategies.ross_momentum.policy.contextual_selection import replay


def bars(lows=(1.9, 2.0, 2.1)):
    return [Candle(low, low + .12, low, low + .08, 100, NOW - timedelta(minutes=offset))
            for low, offset in zip(lows, (17, 12, 7))]


def evaluate(five=None, support=()):
    inputs = snapshot()
    if five is not None:
        inputs.timeframe_candles["5m"] = five
    inputs = replace(inputs, levels=replace(inputs.levels, support_levels=support))
    return replay(ROW, NEWS, inputs, as_of=NOW, round_trip_cost=.01)


def test_absent_five_minute_context_is_not_manufactured():
    chart = evaluate()["chart"]
    assert chart["trend_5m"] is None and chart["support"] is None


def test_five_minute_structure_and_nearest_support():
    result = evaluate(bars(), (1.7, 2.13, 2.5))
    assert result["chart"]["trend_5m"] == "UP"
    assert result["chart"]["support"] == 2.13
    assert result["shadow_focus"]


def test_lower_highs_and_lows_veto_shadow_focus():
    result = evaluate(bars((2.1, 2., 1.9)))
    assert result["chart"]["trend_5m"] == "DOWN"
    assert result["chart"]["room_after_costs"] and not result["shadow_focus"]


def test_nearest_completed_high_limits_room():
    five = bars()
    five[-1] = replace(five[-1], high=2.31)
    result = evaluate(five)
    assert result["chart"]["resistance"] == 2.31
    assert not result["chart"]["room_after_costs"] and not result["shadow_focus"]


@pytest.mark.parametrize("offset", [-3, 2, 6, 12, 17])
def test_future_open_misaligned_or_repeated_bars(offset):
    five = bars()
    five[-1] = replace(five[-1], timestamp=NOW - timedelta(minutes=offset))
    assert evaluate(five)["chart"] is None


@pytest.mark.parametrize("bad", [True, float("nan"), -1])
def test_invalid_support_is_rejected(bad):
    assert evaluate(bars(), (bad,))["chart"] is None
