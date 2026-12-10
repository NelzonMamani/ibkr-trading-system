from dataclasses import replace

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.channel_weakening import detect_weakening


@pytest.mark.parametrize("side", ["SHORT", "LONG"])
def test_failed_reach_needs_previous_rail_visit_and_confirming_midpoint_break(side):
    bars = [Candle(*row, 100) for row in [
        (107, 110, 106, 109), (108, 108.5, 105, 106),
        (106, 110, 105, 109), (109, 109.2, 106, 107)]]
    rails = [(100 + i, 110 + i) for i in range(4)]

    def run(rows):
        if side == "LONG":
            rows = [Candle(220-b.open, 220-b.low, 220-b.high, 220-b.close, b.volume) for b in rows]
            bounds = [(220-hi, 220-lo) for lo, hi in rails]
        else:
            bounds = rails
        return detect_weakening("FAILED_RAIL_REACH_MIDPOINT_BREAK", side, rows, bounds)

    assert run(bars) == ((108, 110, 103) if side == "SHORT" else (112, 110, 117))
    assert run([replace(bars[0], high=108.8, close=108.5), *bars[1:]]) is None
    assert run([*bars[:2], replace(bars[2], high=112), bars[3]]) is None
    assert run([*bars[:3], replace(bars[3], close=108.5)]) is None
