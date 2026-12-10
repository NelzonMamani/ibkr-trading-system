"""Normal runner tests for pre-session standards and session-time EMA confirmation."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.confluence import PriorPeriodLevel, SessionEmaCross
from src.strategies.support_resistance_channel.strategy import ChannelResearchCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_p10_breakout_methods import breakout_fixture
from test_support_resistance_replay import _dispatch


def _entry(opening, quote, side, method="BREAKOUT_RETEST", periods=9):
    start = opening.history[0].timestamp
    if method == "BREAKOUT_RETEST":
        bars, _ = breakout_fixture(method, side)
        bars = [replace(bar, timestamp=start + timedelta(minutes=i)) for i, bar in enumerate(bars)]
    else:
        formation = [(10.30, 10.44, 10.04, 10.30), (10.30, 10.40, 10.06, 10.30)]
        values = formation * (periods // 2 + 1) + [(10.08, 10.16, 10.045, 10.12), (10.12, 10.39, 10.09, 10.37)]
        bars = []
        for i, (op, hi, lo, cl) in enumerate(values):
            if side == "SHORT":
                op, hi, lo, cl = 20-op, 20-lo, 20-hi, 20-cl
            bars.append(Candle(op, hi, lo, cl, 1000, start + timedelta(minutes=i)))
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    quote = replace(quote, bid=bars[-1].close-.005, ask=bars[-1].close+.005,
                    last=bars[-1].close, asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    history = replace(opening.history, bars=tuple(bars), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat())
    replay = ChannelResearchCandidate(opening.candidate, history, .1, timedelta(minutes=4),
                                     geometry="DONCHIAN", method=method, side=side)
    return replay, quote, now


def _prior(replay, period, level):
    # The independent fixture has prior H=11, L=9, C=10 before a translation.
    base = {"HIGH": 11, "LOW": 9, "PIVOT": 10, "S1": 9, "S2": 8, "R1": 11, "R2": 12}[level]
    shift = 10-base
    dates = [12] if period == "PREVIOUS_SESSION" else list(range(2, 7))
    daily = tuple(Candle(10+shift, 11+shift, 9+shift, 10+shift, 12000,
                         datetime(2026, 11, day, 21, tzinfo=timezone.utc)) for day in dates)
    req = replace(replay.history.request_spec, bar_size_setting="1 day", format_date=1,
                  duration_str="2 W", timestamp_semantics="SIM_SESSION_CLOSE")
    stamp = replay.history[0].timestamp - timedelta(minutes=5)
    history = replace(replay.history, bars=daily, request_spec=req, request_id=replay.history.request_id+1,
                      completed_at_utc=stamp.isoformat(), request_dispatched_at_utc=(stamp-timedelta(seconds=2)).isoformat())
    return PriorPeriodLevel(period, level, history)


@pytest.fixture
def confluence_open(measured_opening, monkeypatch):
    configure_measured_replay(monkeypatch, "support_resistance_channel",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-28", "2026-11-13")))
    opening, quote, _ = measured_opening
    return opening, quote


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("period", ["PREVIOUS_SESSION", "PREVIOUS_WEEK"])
@pytest.mark.parametrize("level", ["HIGH", "LOW", "PIVOT", "S1", "S2", "R1", "R2"])
def test_period_level_meets_retested_intraday_rail(confluence_open, side, period, level):
    entry, quote, now = _entry(*confluence_open, side)
    entry = replace(entry, confluence=_prior(entry, period, level))
    intent, = _dispatch(StrategyRunner(), entry, quote, now)
    assert intent.direction == side
    assert intent.setup_metadata["confluence"] == period + "_" + level
    assert intent.setup_metadata["confluence_level"] == pytest.approx(10)
    if period == "PREVIOUS_WEEK":
        assert intent.setup_family_id == "SF_WEEKLY_LEVEL_INTERACTION"


@pytest.mark.parametrize("fault", ["wrong_currency", "missing_monday", "missing_friday", "ignored_half_day",
                                   "wrong_request", "unknown_metric", "current_week", "late_receipt", "zero_volume",
                                   "adjusted_history", "foreign_rail"])
def test_prior_evidence_must_be_complete_and_known_before_session(confluence_open, fault):
    entry, quote, now = _entry(*confluence_open, "SHORT")
    reference = _prior(entry, "PREVIOUS_WEEK", "LOW")
    history = reference.history
    if fault == "wrong_currency":
        history = replace(history, contract_identity=replace(history.contract_identity, currency="GBP"))
    elif fault == "missing_monday":
        history = replace(history, bars=history.bars[1:])
    elif fault == "missing_friday":
        history = replace(history, bars=history.bars[:-1])
    elif fault == "ignored_half_day":
        history = replace(history, bars=(replace(history[0], timestamp=history[0].timestamp-timedelta(hours=3)), *history.bars[1:]))
    elif fault == "wrong_request":
        history = replace(history, request_id=entry.history.request_id)
    elif fault == "current_week":
        history = replace(history, bars=tuple(replace(b,timestamp=b.timestamp+timedelta(days=7)) for b in history))
    elif fault == "late_receipt":
        history = replace(history, completed_at_utc=now.isoformat())
    elif fault == "zero_volume":
        history = replace(history, bars=(*history.bars[:-1], replace(history[-1], volume=0)))
    elif fault == "adjusted_history":
        history = replace(history, request_spec=replace(history.request_spec, what_to_show="ADJUSTED_LAST"))
    elif fault == "foreign_rail":
        reference = replace(reference, level="HIGH")
    else:
        reference = replace(reference, level="invented")
    entry = replace(entry, confluence=replace(reference, history=history))
    assert _dispatch(StrategyRunner(), entry, quote, now) == []


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("periods", [9,20])
def test_channel_edge_confirmation_requires_actual_ema_cross(confluence_open, side, periods):
    entry, quote, now = _entry(*confluence_open, side, "BOUNDARY_REJECTION", periods)
    entry = replace(entry, confluence=SessionEmaCross(periods))
    intent, = _dispatch(StrategyRunner(), entry, quote, now)
    level = intent.setup_metadata["confluence_trigger_level"]
    assert intent.trigger_id == "XL_EMA_RECLAIM"
    assert intent.setup_metadata["ema_periods"] == periods
    assert quote.bid > level if side == "LONG" else quote.ask < level
    # A weaker close still confirms the local pivot, but cannot reclaim this EMA.
    weaker = 10.18 if side == "LONG" else 9.82
    bars = (*entry.history.bars[:-1], replace(entry.history[-1], close=weaker))
    invalid = replace(entry, history=replace(entry.history, bars=bars))
    assert _dispatch(StrategyRunner(), invalid, quote, now) == []


def test_weekly_level_accounts_for_a_closed_monday_and_early_friday(confluence_open, monkeypatch):
    from datetime import date

    holidays, halves = {date(2026, 11, 2)}, {date(2026, 11, 6)}
    configure_measured_replay(monkeypatch, "support_resistance_channel",
        MARKET_HOLIDAYS=holidays, MARKET_HALF_DAYS=halves,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-28", "2026-11-13", holidays=holidays, halves=halves)))
    entry, quote, now = _entry(*confluence_open, "SHORT")
    ref = _prior(entry, "PREVIOUS_WEEK", "LOW")
    early = replace(ref.history[-1], timestamp=ref.history[-1].timestamp-timedelta(hours=3))
    correct = replace(ref, history=replace(ref.history, bars=(*ref.history.bars[1:-1], early)))
    intent, = _dispatch(StrategyRunner(), replace(entry, confluence=correct), quote, now)
    assert intent.setup_metadata["confluence_first_close_utc"].startswith("2026-11-03")
    assert intent.setup_metadata["confluence_last_close_utc"] == "2026-11-06T18:00:00+00:00"
    assert _dispatch(StrategyRunner(), replace(entry, confluence=ref), quote, now) == []
