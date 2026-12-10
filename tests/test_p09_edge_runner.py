from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.edges import EDGE_METHODS, EDGE_FAMILIES
from src.strategies.range_bound_fade.strategy import RangeFadeResearchCandidate
from test_p09_edge_fades import edge_rows
from test_range_bound_fade_replay import _dispatch, measured_fade
from test_opening_drive_strategy_modes import measured_opening


def edge_case(measured_fade, method, side):
    base, _, quote, _ = measured_fade
    raw, rails = edge_rows(method, side)
    start = base.history.bars[0].timestamp
    bars = tuple(Candle(b.open, b.high, b.low, b.close, b.volume, start + timedelta(minutes=i))
                 for i, b in enumerate(raw))
    now = start + timedelta(minutes=len(bars), seconds=2)
    history = replace(base.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=bars[-1].close, bid=bars[-1].close-.01, ask=bars[-1].close+.01,
                    asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    row = RangeFadeResearchCandidate(base.candidate, history, .1, base.maximum_hold,
                                     len(raw)-EDGE_METHODS[method], method, side)
    return row, quote, now, rails


@pytest.mark.parametrize("method", sorted(EDGE_METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_normal_runner_detects_edge_and_midpoint(measured_fade, method, side):
    row, quote, now, rails = edge_case(measured_fade, method, side)
    runner = StrategyRunner()
    idea, = _dispatch(runner, row, quote, now)
    assert idea.direction == side and idea.setup_family_id == EDGE_FAMILIES[method]
    if method == "DISLOCATION_TO_PREPROBE_VWAP":
        baseline = row.history.bars[:-2]
        vwap = sum((b.high+b.low+b.close)*b.volume/3 for b in baseline)/sum(b.volume for b in baseline)
        assert idea.take_profit_price == pytest.approx(vwap)
    else:
        assert idea.take_profit_price == sum(rails[-1])/2
    assert _dispatch(runner, row, quote, now) == []
