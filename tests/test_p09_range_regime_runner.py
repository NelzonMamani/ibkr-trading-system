from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.strategy import RangeFadeResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_range_bound_fade_replay import _dispatch, measured_fade


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("condition", ["balanced", "efficient_trend", "persistent_pressure"])
def test_identical_rejection_depends_on_preexisting_balance(measured_fade, side, condition):
    base, _, quote, _ = measured_fade
    start = base.history.bars[0].timestamp
    closes = [104, 106] * 4
    if condition == "efficient_trend":
        closes = [101 + i*.8 for i in range(8)]
    elif condition == "persistent_pressure":
        closes = [104, 106, 104, 106, 101.9, 101.8, 101.7, 101.6]
    bars = [Candle(105, 110, 100, close, 100) for close in closes]
    bars.extend([Candle(100.6, 101.2, 99.3, 100.9, 100), Candle(100.9, 103.5, 100.7, 103, 100)])
    if side == "SHORT":
        bars = [Candle(200-b.open, 200-b.low, 200-b.high, 200-b.close, b.volume) for b in bars]
    bars = tuple(replace(bar, timestamp=start+timedelta(minutes=i)) for i, bar in enumerate(bars))
    now = start + timedelta(minutes=len(bars), seconds=2)
    history = replace(base.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    price = bars[-1].close
    quote = replace(quote, last=price, bid=price-.01, ask=price+.01, asof_utc=now,
                    market_timestamp_utc=now-timedelta(seconds=1))
    row = RangeFadeResearchCandidate(base.candidate, history, .1, base.maximum_hold, len(closes),
                                     "WICK_SWEEP_RECLAIM", side)
    ideas = _dispatch(StrategyRunner(), row, quote, now)
    assert [idea.direction for idea in ideas] == ([side] if condition == "balanced" else [])
