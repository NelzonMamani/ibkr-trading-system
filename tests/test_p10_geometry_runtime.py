from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.geometry import GEOMETRY_METHODS, channel_bounds
from src.strategies.support_resistance_channel.strategy import ChannelResearchCandidate
from test_p10_channel_geometry import oscillations
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import _dispatch, measured_channel


@pytest.mark.parametrize("geometry", sorted(GEOMETRY_METHODS))
@pytest.mark.parametrize("side", ("LONG", "SHORT"))
def test_each_geometry_admits_an_executable_break_in_either_direction(measured_channel, geometry, side):
    replay, _, quote, _ = measured_channel
    first = replay.history.bars[0].timestamp
    slope = {"ASCENDING": .1, "DESCENDING": -.1}.get(geometry, 0)
    prior = [replace(bar, open=bar.open + 20, high=bar.high + 20, low=bar.low + 20,
                     close=bar.close + 20, timestamp=first + timedelta(minutes=i))
             for i, bar in enumerate(oscillations(slope))]
    lo, hi = channel_bounds(geometry, prior + [None], len(prior))[-1]
    rail, sign = (hi, 1) if side == "LONG" else (lo, -1)
    cl = rail + sign * .12
    op = rail - sign * .1
    bar = Candle(op, max(op, cl) + .02, min(op, cl) - .02, cl, 1000, first + timedelta(minutes=len(prior)))
    now = bar.timestamp + timedelta(minutes=1, seconds=2)
    history = replace(replay.history, bars=tuple(prior + [bar]), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    quote = replace(quote, last=cl, bid=cl - .005, ask=cl + .005, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    candidate = ChannelResearchCandidate(replay.candidate, history, replay.target_r, replay.maximum_hold,
                                         geometry=geometry, method="DIRECT_CHANNEL_BREAK", side=side)
    intent, = _dispatch(StrategyRunner(), candidate, quote, now)
    assert intent.setup_metadata["channel_geometry"] == geometry
    assert intent.setup_metadata["channel_method"] == "DIRECT_CHANNEL_BREAK"
    assert intent.direction == side
    assert intent.synthetic
