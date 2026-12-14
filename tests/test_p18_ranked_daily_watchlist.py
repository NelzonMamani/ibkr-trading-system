"""Normal runner integration for monthly excess momentum and warmed daily MACD."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json


from src.strategies.trend_following_classic.excess_monthly import MonthlyGrossReturn
from src.strategy.strategy_runner import StrategyRunner
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_p18_classic_watchlist import classic, run
from test_relative_strength_rotation_replay import rotation


def test_monthly_cash_excess_new_month_first_session_uses_known_paired_returns(classic):
    base, quote, now = classic
    data = []
    for i in range(13):
        year, month = divmod(2025 * 12 + 9 + i, 12)
        next_year, next_month = divmod(2025 * 12 + 10 + i, 12)
        publication = datetime(next_year, next_month + 1, 1, 12, tzinfo=timezone.utc)
        data.append(MonthlyGrossReturn(base.candidate.con_id, date(year, month + 1, 1),
                                       1.0 if i == 0 else 1.018 if i == 12 else 1.01,
                                       1.01, publication, 'USD_CASH'))
    idea = replace(base, method='CASH_EXCESS_12M', monthly_returns=tuple(data))
    runner = StrategyRunner()
    delayed = replace(data[-1], known_at=now)
    assert run(runner, replace(idea, monthly_returns=(*data[:-1], delayed)), quote, now) == []
    wrong = replace(data[-1], con_id=98)
    assert run(runner, replace(idea, monthly_returns=(*data[:-1], wrong)), quote, now) == []
    signal, = run(runner, idea, quote, now)
    assert signal.pattern_name == 'CASH_EXCESS_12M' and signal.synthetic
    assert run(runner, idea, quote, now) == []


def test_macd_starts_only_after_warmup_and_fresh_cross(classic, monkeypatch):
    base, quote, now = classic
    daily = base.daily_history
    configure_measured_replay(monkeypatch, 'trend_following_classic',
                              MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-09-01', '2026-11-03')),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    prefix = []
    day = daily[0].timestamp
    while len(prefix) < 16:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            prefix.append(replace(daily[0], timestamp=day))
    bars = tuple(replace(bar, open=10., close=10., high=10.05, low=9.95)
                 for bar in (*reversed(prefix), *daily.bars))
    idea = replace(base, method='MACD_SIGNAL', daily_history=replace(daily, bars=bars))
    runner = StrategyRunner()
    assert run(runner, idea, quote, now) == []
    crossed = bars[:-1] + (replace(bars[-1], close=10.5, high=10.55),)
    idea = replace(idea, daily_history=replace(daily, bars=crossed))
    signal, = run(runner, idea, quote, now)
    assert signal.pattern_name == 'MACD_SIGNAL' and signal.synthetic
