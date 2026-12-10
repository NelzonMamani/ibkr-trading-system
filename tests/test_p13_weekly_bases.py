from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import json

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from test_next_session_catalyst import receipt
from test_p13_narrow_day import narrow, rotation, measured_opening
from test_opening_drive_strategy_modes import configure_measured_replay
from test_volatility_contraction_replay import _dispatch


@pytest.mark.parametrize("kind", ["THREE_WEEKS_TIGHT", "WEEKLY_FLAT_BASE"])
@pytest.mark.parametrize("fault", [None, "missing_session", "wide", "future"])
def test_weekly_pivots(narrow, monkeypatch, kind, fault):
    replay, quote, now = narrow
    configure_measured_replay(monkeypatch, "volatility_contraction_breakout",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-08-01", "2026-11-03")),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    last = replay.daily_history[-1].timestamp
    days = []
    for i in reversed(range(49)):
        d = last.date() - timedelta(days=i)
        if d.weekday() < 5:
            ts = datetime.combine(d, time(16), ZoneInfo("America/New_York")).astimezone(timezone.utc)
            days.append(Candle(10.3, 10.60, 9.95, 10.41, 200000, ts))
    if fault == "wide":
        days[-1] = replace(days[-1], low=8., close=10.12)
    elif fault == "missing_session":
        del days[-7]
    history = replace(replay.daily_history, bars=tuple(days))
    if fault == "future":
        history = replace(history, completed_at_utc=now.isoformat())
    runner = StrategyRunner()
    entry = replace(replay, daily_history=history, variant=kind)
    results = _dispatch(runner, entry, quote, now)
    if fault:
        assert results == []
    else:
        intent, = results
        assert intent.setup_metadata["weekly_base_variant"] == kind
        assert intent.stop_loss_price == 9.95
        assert _dispatch(runner, entry, quote, now) == []
