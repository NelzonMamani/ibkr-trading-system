from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.watch_chart import build_watch_chart
from src.strategies.ross_momentum.policy.contextual_selection import replay

END = datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc)
NOW = END + timedelta(seconds=12)
ROW = dict(symbol="TEST", session="MORNING", last_price=2.28, data_quality_flags=["NEWS_DELAYED"],
           catalyst_status="DATA_UNAVAILABLE", bid=2.27, ask=2.28, vwap=2.1)
BARS = [Candle(2, 2.8, 1.99, 2, 80, END-timedelta(minutes=i)) for i in range(20, 3, -1)] + [
    Candle(2.16, 2.19, 2.1, 2.18, 110, END-timedelta(minutes=3)),
    Candle(2.18, 2.20, 2.15, 2.17, 80, END-timedelta(minutes=2)),
    Candle(2.20, 2.95, 2.19, 2.28, 300, END-timedelta(minutes=1))]


def test_real_prior_levels_and_completed_only():
    chart = build_watch_chart(ROW, tuple(BARS), as_of=NOW)
    assert chart == build_watch_chart(ROW, BARS + [Candle(5, 10, 4, 9, 400, END)], as_of=NOW)
    assert chart.indicators.ema9 > chart.indicators.ema20
    assert chart.indicators.ema50 is None
    assert chart.data_quality_flags == ["NEWS_DELAYED"]
    assert max(chart.levels.resistance_levels) == 2.8
    result = replay(ROW, {}, chart, as_of=NOW, round_trip_cost=.01)
    assert result["chart"]["resistance"] == 2.8
    assert result["chart"]["room_after_costs"]


@pytest.mark.parametrize("bars", [
    BARS[1:], BARS[:-1], BARS[:10]+BARS[11:], BARS+BARS[-1:],
    BARS+[replace(BARS[-1], timestamp=END+timedelta(minutes=1))],
    BARS[:-1]+[replace(BARS[-1], timestamp=END.replace(tzinfo=None))],
    BARS[:-1]+[replace(BARS[-1], high=2)], BARS[:-1]+[replace(BARS[-1], volume=True)],
    BARS[:-1]+[replace(BARS[-1], low=float("nan"))],
])
def test_bad_history_returns_no_chart(bars):
    assert build_watch_chart(ROW, bars, as_of=NOW) is None
