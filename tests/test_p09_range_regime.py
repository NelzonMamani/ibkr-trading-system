from dataclasses import replace

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.regime import measure_range


@pytest.fixture
def balanced():
    return [Candle(11.5, 12, 11, close, 1000) for close in (11.4, 11.6) * 4]


def test_balanced_repeatedly_tested_rails(balanced):
    assert measure_range(balanced) == (11, 12)
    assert measure_range(balanced[:5]) is None


@pytest.mark.parametrize("extreme", ["high", "low"])
def test_isolated_wick_cannot_define_a_box(balanced, extreme):
    balanced[2] = replace(balanced[2], **{extreme: 12.5 if extreme == "high" else 10.5})
    assert measure_range(balanced) is None


@pytest.mark.parametrize("direction", [1, -1])
def test_trend_inside_historical_extremes_cannot_be_faded(balanced, direction):
    trend = [replace(b, close=11.5 + direction * (i-3) * .06) for i, b in enumerate(balanced)]
    assert measure_range(trend) is None


@pytest.mark.parametrize("price", [11.1, 11.9])
def test_persistent_edge_acceptance_invalidates_balance(balanced, price):
    bars = balanced[:4] + [replace(b, close=price) for b in balanced[4:]]
    assert measure_range(bars) is None


@pytest.mark.parametrize("changes", [dict(close=float("nan")), dict(volume=0), dict(high=11.1)])
def test_bad_history(balanced, changes):
    bars = [replace(balanced[0], **changes), *balanced[1:]]
    assert measure_range(bars) is None
