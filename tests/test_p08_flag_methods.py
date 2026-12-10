from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.flags import METHODS, detect


CASES = [(method, side) for method in METHODS for side in ("LONG", "SHORT")
         if (method != "BULL_FLAG_BREAK" or side == "LONG")
         and (method != "BEAR_FLAG_BREAK" or side == "SHORT")]


def flag_bars(method, side):
    reference = [(10, 10.1, 9.9, 10.03, 1000)] * 8
    pole = [(10, 10.37, 9.99, 10.34, 1700), (10.34, 10.76, 10.31, 10.72, 1600),
            (10.73, 11.12, 10.71, 11.08, 1800)]
    flag = [(11.08, 11.11, 10.94, 10.98, 800), (10.98, 11.10, 10.93, 11.02, 850),
            (11.02, 11.11, 10.95, 11.05, 700)]
    if method in ("BULL_FLAG_BREAK", "BEAR_FLAG_BREAK"):
        flag = [(11.03, 11.10, 10.91, 10.95, 800), (10.94, 11.04, 10.85, 10.91, 700),
                (10.92, 10.98, 10.79, 10.87, 600)]
    if method == "CONTRACTING_PENNANT_BREAK":
        flag = [(11.04, 11.11, 10.76, 10.94, 800), (10.94, 11.06, 10.83, 11.00, 700),
                (11.00, 11.02, 10.89, 10.96, 600)]
    finish = [(11.00, 11.40, 10.98, 11.27, 1800)]
    if method == "FLAG_EDGE_RECLAIM":
        finish = [(10.99, 11.02, 10.85, 10.90, 900), (10.92, 11.25, 10.89, 11.13, 1800)]
    if method == "FLAG_MEASURED_SECOND_LEG":
        finish = [(11.04, 11.23, 11.01, 11.19, 1500), (11.20, 11.49, 11.12, 11.38, 1800)]
    bars = [Candle(*row) for row in reference + pole + flag + finish]
    if side == "SHORT":
        bars = [Candle(24-b.open, 24-b.low, 24-b.high, 24-b.close, b.volume) for b in bars]
    return bars


@pytest.mark.parametrize("method,side", CASES)
def test_flag_requires_real_pole_pause_and_wide_participating_break(method, side):
    bars = flag_bars(method, side)
    def run(rows):
        return detect(method, side, rows, SimpleNamespace(baseline_bars=8), None)
    trigger, stop, target = run(bars)
    if side == "LONG":
        assert stop < trigger < bars[-1].close < target
    else:
        assert target < bars[-1].close < trigger < stop
    assert run(bars[:8] + [replace(x, volume=400) for x in bars[8:11]] + bars[11:]) is None
    assert run(bars[:-1]+[replace(bars[-1], volume=300)]) is None
    assert run(bars[:11]+[replace(x, volume=2500) for x in bars[11:14]]+bars[14:]) is None


def test_pennant_cannot_be_a_parallel_pullback_and_bull_flag_has_one_direction():
    replay = SimpleNamespace(baseline_bars=8)
    assert detect("CONTRACTING_PENNANT_BREAK","LONG",flag_bars("BULL_FLAG_BREAK","LONG"),replay,None) is None
    assert detect("BULL_FLAG_BREAK","SHORT",flag_bars("BEAR_FLAG_BREAK","SHORT"),replay,None) is None
