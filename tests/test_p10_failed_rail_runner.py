from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.strategy import ChannelResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import _dispatch, measured_channel
from test_p10_channel_geometry import oscillations


def failed_reach_case(measured_channel, side):
    replay, _, quote, _ = measured_channel
    rows = oscillations(.1) + [
        Candle(14, 14.95, 13.9, 14.8, 100),
        Candle(14.55, 14.6, 12.9, 13.1, 100),
        Candle(13.2, 14.65, 13.1, 14.45, 100),
        Candle(14.2, 14.3, 12.55, 12.65, 100)]
    if side == "LONG":
        rows = [Candle(30-b.open, 30-b.low, 30-b.high, 30-b.close, b.volume) for b in rows]
    start = replay.history.bars[0].timestamp
    bars = tuple(replace(b, timestamp=start + timedelta(minutes=i)) for i, b in enumerate(rows))
    now = start + timedelta(minutes=len(bars), seconds=2)
    history = replace(replay.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    row = ChannelResearchCandidate(replay.candidate, history, 1.0, replay.maximum_hold,
                                   "ASCENDING" if side == "SHORT" else "DESCENDING",
                                   "FAILED_RAIL_REACH_MIDPOINT_BREAK", side)
    price = bars[-1].close
    quote = replace(quote, last=price, ask=price+.01, bid=price-.01, asof_utc=now,
                    market_timestamp_utc=now-timedelta(seconds=1))
    return row,quote,now


@pytest.mark.parametrize("side", ["SHORT", "LONG"])
def test_failed_reach_enters_only_after_midpoint_break(measured_channel, side):
    row,quote,now = failed_reach_case(measured_channel,side)
    intents = _dispatch(StrategyRunner(), row, quote, now)
    assert len(intents) == 1
    assert intents[0].direction == side
