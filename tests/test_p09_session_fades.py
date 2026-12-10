from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.session_level_fades import SESSION_METHODS
from src.strategies.range_bound_fade.strategy import RangeFadeResearchCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening, receipt
from test_range_bound_fade_replay import measured_fade, _dispatch


def _case(measured_fade, method, side, count=None, opened=None):
    original, _, quote, _ = measured_fade
    opened = opened or original.history[0].timestamp
    if count is None:
        count = 60 if method == "INITIAL_BALANCE_FAILED_EXTENSION" else 8
    rows = [(10.5, 11., 10., 10.4 if i % 2 else 10.6, 1000)
            for i in range(count)]
    rows += [(10.4, 10.45, 9.88, 9.96, 1000), (9.96, 10.18, 9.92, 10.12, 1000)]
    if side == "SHORT":
        rows = [(21-o, 21-l, 21-h, 21-c, v) for o,h,l,c,v in rows]
    bars = tuple(Candle(*row, opened + timedelta(minutes=i)) for i,row in enumerate(rows))
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    hist = replace(original.history, bars=bars,
                   request_spec=replace(original.history.request_spec, duration_str=f"{(len(bars) + 1) * 60} S"),
                   request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                   completed_at_utc=now.isoformat())
    quote = replace(quote, last=bars[-1].close, bid=bars[-1].close-.005, ask=bars[-1].close+.005,
                    asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    row = RangeFadeResearchCandidate(original.candidate, hist, 1., timedelta(minutes=5), count, method, side)
    return row, quote, now


def _previous(row, stamp):
    req = replace(row.history.request_spec, bar_size_setting="1 day", format_date=1,
                  duration_str="1 D", timestamp_semantics="SIM_SESSION_CLOSE")
    observed = row.history[0].timestamp - timedelta(minutes=5)
    history = replace(row.history, request_spec=req, request_id=row.history.request_id+1,
                      bars=(Candle(10.3,11.,10.,10.5,10000,stamp),),
                      request_dispatched_at_utc=(observed-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=observed.isoformat())
    return replace(row, previous_history=history)


@pytest.mark.parametrize("side", ["LONG","SHORT"])
@pytest.mark.parametrize("method", sorted(set(SESSION_METHODS) - {"AGED_TWENTY_SESSION_EXTREME_REENTRY"}))
def test_official_session_level_can_trigger_from_regular_session_runner(measured_fade, method, side):
    row, quote, now = _case(measured_fade, method, side)
    if method == "PREVIOUS_SESSION_EXTREME_REENTRY":
        row = _previous(row, datetime(2026,11,12,21,tzinfo=timezone.utc))
    intent, = _dispatch(StrategyRunner(), row, quote, now)
    assert intent.direction == side
    assert intent.stop_loss_price == pytest.approx(9.88 if side == "LONG" else 11.12)
    assert intent.take_profit_price == pytest.approx(10.5)


@pytest.mark.parametrize("fault", ["wrong_day","missing_history","late_receipt","cross_instrument",
                                    "premature","unrelated_rail","no_recovery","wrong_open"])
def test_failed_session_auctions_require_exact_reference_and_confirmation(measured_fade, fault):
    method = "INITIAL_BALANCE_FAILED_EXTENSION" if fault == "premature" else "PREVIOUS_SESSION_EXTREME_REENTRY"
    row, quote, now = _case(measured_fade, method, "LONG", count=8)
    stamp = datetime(2026,11,12,21,tzinfo=timezone.utc)
    if fault == "wrong_day":
        stamp -= timedelta(days=1)
    row = _previous(row, stamp)
    daily = row.previous_history
    if fault == "missing_history":
        row = replace(row, previous_history=None)
    elif fault == "late_receipt":
        row = replace(row, previous_history=replace(daily, completed_at_utc=now.isoformat()))
    elif fault == "cross_instrument":
        row = replace(row, previous_history=replace(daily, contract_identity=replace(daily.contract_identity, symbol="QQQ")))
    elif fault == "unrelated_rail":
        row = replace(row, previous_history=replace(daily, bars=(replace(daily[0], low=9.),)))
    elif fault == "no_recovery":
        row = replace(row, history=replace(row.history, bars=(*row.history.bars[:-1], replace(row.history[-1],close=9.95))))
    elif fault == "wrong_open":
        row = replace(row, history=replace(row.history,bars=row.history.bars[1:]))
    assert _dispatch(StrategyRunner(),row,quote,now) == []


def test_previous_close_on_the_day_after_thanksgiving(measured_fade, monkeypatch):
    configure_measured_replay(monkeypatch, "range_bound_fade", MARKET_HOLIDAYS={date(2026,11,26)},
                              MARKET_HALF_DAYS={date(2026,11,27)},
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-23","2026-11-27", holidays=(date(2026,11,26),), halves=(date(2026,11,27),))))
    opened = datetime(2026,11,27,14,30,tzinfo=timezone.utc)
    row,quote,now = _case(measured_fade, "PREVIOUS_SESSION_EXTREME_REENTRY","LONG",opened=opened)
    row = _previous(row, datetime(2026,11,25,21,tzinfo=timezone.utc))
    assert len(_dispatch(StrategyRunner(),row,quote,now)) == 1
    row = _previous(row, datetime(2026,11,26,21,tzinfo=timezone.utc))
    assert _dispatch(StrategyRunner(),row,quote,now) == []


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("fault", [None, "recent_repeat", "missing_session", "earlier_sweep"])
def test_failed_twenty_session_extreme_uses_actual_exchange_closes(measured_fade, monkeypatch, side, fault):
    configure_measured_replay(monkeypatch, "range_bound_fade",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-01","2026-11-13")))
    row, quote, now = _case(measured_fade, "AGED_TWENTY_SESSION_EXTREME_REENTRY", side)
    cutoff = row.history[0].timestamp
    dates = []
    cursor = cutoff.date() - timedelta(days=1)
    while len(dates) < 20:
        if cursor.weekday() < 5:
            stamp = datetime(cursor.year,cursor.month,cursor.day,16,tzinfo=ZoneInfo("America/New_York"))
            dates.insert(0,stamp.astimezone(timezone.utc))
        cursor -= timedelta(days=1)
    row = _previous(row,dates[-1])
    daily = tuple(Candle(10.4,11. if i == 16 else 10.9,10. if i == 16 else 10.1,
                         10.6,10000,stamp) for i,stamp in enumerate(dates))
    if fault == "recent_repeat":
        daily = (*daily[:-1],replace(daily[-1], high=11., low=10.))
    elif fault == "missing_session":
        daily = daily[1:]
    elif fault == "earlier_sweep":
        bars = row.history.bars
        row = replace(row,history=replace(row.history,bars=(replace(bars[0],high=11.2,low=9.8),*bars[1:])))
    history = replace(row.previous_history,bars=daily,
                      request_spec=replace(row.previous_history.request_spec,duration_str="1 M"))
    intents = _dispatch(StrategyRunner(),replace(row,previous_history=history),quote,now)
    assert len(intents) == int(fault is None)
