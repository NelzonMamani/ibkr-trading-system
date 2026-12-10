from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.boundary import BOUNDARY_METHODS
from src.strategies.support_resistance_channel.strategy import ChannelResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import _dispatch, measured_channel
from test_p10_boundary_methods import Bar, _mirror, _PATH


def boundary_runtime_case(measured_channel, method, side):
    channel, _, quote, _ = measured_channel
    initial = channel.history.bars[0].timestamp
    rail_touch = Bar(101., 110., 100., 101.6)
    interior = Bar(101.6, 102., 101., 101.4)
    baseline = [rail_touch, interior, rail_touch, interior, rail_touch, interior]
    episode = _PATH[method][-BOUNDARY_METHODS[method]:]
    raw = baseline + episode
    if side == "SHORT":
        raw = list(map(_mirror, raw))
    bars = tuple(Candle(b.open, b.high, b.low, b.close, b.volume, initial + timedelta(minutes=i))
                 for i, b in enumerate(raw))
    now = initial + timedelta(minutes=len(bars), seconds=2)
    history = replace(channel.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=bars[-1].close, bid=bars[-1].close-0.01, ask=bars[-1].close+0.01,
                    asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    candidate = ChannelResearchCandidate(channel.candidate, history, 0.5, channel.maximum_hold,
                                         geometry="HORIZONTAL", method=method, side=side)
    return candidate, quote, now


@pytest.mark.parametrize("method", BOUNDARY_METHODS)
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_boundary_method_from_timestamped_session_to_normal_strategy_runner(measured_channel, method, side):
    candidate, quote, now = boundary_runtime_case(measured_channel, method, side)
    runner = StrategyRunner()
    intent, = _dispatch(runner, candidate, quote, now)
    assert intent.setup_metadata["channel_method"] == method
    assert intent.direction == side and intent.synthetic
    assert intent.take_profit_price == (110 if side == "LONG" else 90)
    assert intent.entry_price == (quote.ask if side == "LONG" else quote.bid)
    assert not _dispatch(runner, candidate, quote, now)
