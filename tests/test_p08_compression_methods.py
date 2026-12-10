from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.compression import METHODS, detect


def shape_history(method, side):
    def bar(lo, hi, close=10.0):
        return Candle(close, hi, lo, close, 1000)
    # Large earlier trading span, then a cluster of observations near the rail.
    bars = [bar(9.8, 10.2, 10 + (.1 if i % 2 else -.1)) for i in range(44)]
    bars[-20] = bar(8.9, 11.1)
    if method in {"BB_KELTNER_RELEASE", "BANDWIDTH_LOW_RELEASE"}:
        for i in range(19):
            bars[-19+i] = bar(9.97, 10.03, 10 + (.01 if i%2 else -.01))
        current = Candle(10.01, 11.16, 10.0, 11.12, 1500)
    elif method == "PROGRESSIVE_COIL_RELEASE":
        for j, width in enumerate((.20, .12, .06)):
            for k in range(3):
                bars[-9+j*3+k] = bar(10-width, 10+width)
        current = Candle(10.02, 10.51, 10.0, 10.49, 1500)
    else:
        if method == "TRUE_RANGE_COMPRESSION_RELEASE":
            bars[-3:] = [bar(9.95, 10.05)] * 3
        else:
            bars[-3:] = [bar(9.86, 10.14), bar(9.90, 10.10), bar(9.95, 10.05)]
        current = Candle(10.02, 10.51, 10.0, 10.49, 1500)
    bars.append(current)
    return bars if side == "LONG" else [Candle(20-b.open, 20-b.low, 20-b.high, 20-b.close, b.volume) for b in bars]


@pytest.mark.parametrize("method", sorted(k for k in METHODS if not k.startswith("DAILY_")))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_distinct_release_needs_direction_and_participation(method, side):
    bars = shape_history(method, side)
    args = SimpleNamespace(baseline_bars=20), None
    levels = detect(method, side, bars, *args)
    assert levels is not None
    anchor, stop, target = levels
    close = bars[-1].close
    assert (stop < anchor < close < target) if side == "LONG" else (target < close < anchor < stop)
    assert detect(method, side, [*bars[:-1], replace(bars[-1], volume=100)], *args) is None
    assert detect(method, side, [*bars[:-1], replace(bars[-1], close=bars[-1].open)], *args) is None


@pytest.mark.parametrize("method", sorted(k for k in METHODS if not k.startswith("DAILY_")))
def test_release_only_without_preceding_compression_is_insufficient(method):
    bars = [Candle(10.0, 10.01, 9.99, 10.0, 1000)] * 44
    if method == "BB_KELTNER_RELEASE":
        bars = [Candle(p, p+.01, p-.01, p, 1000) for p in (9.5, 10.5)*22]
    bars.append(Candle(10., 11.16, 10., 11.12, 1500))
    assert detect(method, "LONG", bars, SimpleNamespace(baseline_bars=20), None) is None
