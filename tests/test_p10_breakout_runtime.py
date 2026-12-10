from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.support_resistance_channel.breakout import BREAKOUT_METHODS
from src.strategies.support_resistance_channel.strategy import ChannelResearchCandidate
from test_p10_breakout_methods import breakout_fixture
from test_support_resistance_replay import _dispatch, measured_channel, measured_opening


def breakout_case(measured_channel, method, side):
    base, _, quote, _ = measured_channel
    formation = "HORIZONTAL"
    if method == "TREND_CHANNEL_ACCELERATION":
        formation = "ASCENDING" if side == "LONG" else "DESCENDING"
    if method == "COUNTERTREND_CHANNEL_BREAK":
        formation = "DESCENDING" if side == "LONG" else "ASCENDING"
    rows, _ = breakout_fixture(method, side)
    start = base.history.bars[0].timestamp
    bars = tuple(replace(row, timestamp=start + timedelta(minutes=i)) for i, row in enumerate(rows))
    end = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    history = replace(base.history, bars=bars, completed_at_utc=end.isoformat(),
                      request_dispatched_at_utc=(end - timedelta(seconds=1)).isoformat())
    px = bars[-1].close
    quote = replace(quote, last=px, bid=px-.001, ask=px+.001, asof_utc=end,
                    bid_size=100, ask_size=100, market_timestamp_utc=end-timedelta(seconds=1))
    research = ChannelResearchCandidate(base.candidate, history, .50, base.maximum_hold,
                                        formation, method, side)
    return research, quote, end


@pytest.mark.parametrize("method", sorted(BREAKOUT_METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_breakout_reaches_normal_strategy_runner(measured_channel, method, side):
    item, quote, now = breakout_case(measured_channel, method, side)
    runner = StrategyRunner()
    idea, = _dispatch(runner, item, quote, now)
    assert idea.direction == side and idea.setup_metadata["channel_method"] == method
    if method == "ABC_MEASURED_MOVE_CONTINUATION":
        assert idea.trigger_id == "XL_MEASURED_MOVE"
    assert idea.entry_price == (quote.ask if side == "LONG" else quote.bid)
    assert _dispatch(runner, item, quote, now) == []
