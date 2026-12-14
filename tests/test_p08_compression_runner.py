from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.compression import DAILY_LOOKBACKS, METHODS
from src.strategies.volatility_expansion.strategy import ExpansionResearchCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_p08_compression_methods import shape_history
from test_relative_strength_rotation_replay import rotation
from test_volatility_expansion_replay import _dispatch, expansion_evidence


@pytest.mark.parametrize("method", sorted(METHODS.keys()-DAILY_LOOKBACKS.keys()))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_minute_compression_reaches_normal_runner(expansion_evidence, method, side):
    template, quote, _ = expansion_evidence
    start = template.history.bars[0].timestamp
    bars = tuple(replace(b, timestamp=start+timedelta(minutes=i)) for i,b in enumerate(shape_history(method, side)))
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    history = replace(template.history, bars=bars,
                      request_spec=replace(template.history.request_spec, duration_str="3600 S"),
                      request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(), completed_at_utc=now.isoformat())
    row = ExpansionResearchCandidate(template.candidate, history, .20, template.maximum_hold, 20, method, side)
    p = bars[-1].close
    quote = replace(quote, last=p, bid=p-.001, ask=p+.001, asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    intent, = _dispatch(StrategyRunner(), row, quote, now)
    assert intent.direction == side and intent.setup_family_id == METHODS[method][0]


@pytest.fixture
def daily_release(rotation, monkeypatch):
    item, _, quotes, _ = rotation
    configure_measured_replay(monkeypatch, "volatility_expansion",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-01","2026-11-03")),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    days = [Candle(10.2, 11., 9.5, 10.1, 200000, day.timestamp) for day in item.daily_history[-7:]]
    days[-1] = replace(days[-1], high=10.6, low=9.95)
    return item, replace(item.daily_history, bars=tuple(days)), quotes[item.symbol]


@pytest.mark.parametrize("method", sorted(DAILY_LOOKBACKS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_next_session_narrow_day_uses_matching_completed_daily_history(daily_release, method, side):
    item, daily, quote = daily_release
    mirror = 20.55
    rows = item.history.bars
    if side == "SHORT":
        rows = [Candle(mirror-b.open, mirror-b.low, mirror-b.high, mirror-b.close, b.volume, b.timestamp) for b in rows]
    history = replace(item.history, bars=tuple(rows))
    row = ExpansionResearchCandidate(item.candidate, history, .5, item.maximum_hold, 6, method, side, daily)
    p = rows[-1].close
    q = replace(quote, last=p, bid=p-.005, ask=p+.005)
    now = quote.asof_utc
    intent, = _dispatch(StrategyRunner(), row, q, now)
    assert intent.direction == side
    late = replace(daily, completed_at_utc=now.isoformat())
    assert _dispatch(StrategyRunner(), replace(row, previous_history=late), q, now) == []
