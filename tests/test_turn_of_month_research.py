from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.time_based_seasonality.strategy import (
    FirstSessionOfMonthReplayCandidate, HolidayReopeningReplayCandidate, TurnOfMonthReplayCandidate,
    measure_first_session_of_month, measure_holiday_reopening, measure_turn_of_month,
)
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "time_based_seasonality"


@pytest.fixture
def turn_of_month(measured_opening, monkeypatch):
    opening, _, _ = measured_opening
    holiday = date(2026, 11, 26)
    half_day = date(2026, 11, 27)
    configure_measured_replay(
        monkeypatch, STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-25", "2026-12-04", holidays=(holiday,), halves=(half_day,))),
        MARKET_HOLIDAYS={holiday}, MARKET_HALF_DAYS={half_day},
    )
    close_times = [(11, 27, 18), (11, 30, 21), (12, 1, 21), (12, 2, 21), (12, 3, 21)]
    bars = tuple(Candle(100 + index, 102 + index, 99 + index, 100 + index, 1000,
                        datetime(2026, month, day, hour, tzinfo=timezone.utc))
                 for index, (month, day, hour) in enumerate(close_times))
    observed = bars[-1].timestamp + timedelta(seconds=1)
    now = datetime(2026, 12, 4, 17, 6, tzinfo=timezone.utc)
    history = replace(opening.history, bars=bars,
                      request_spec=replace(opening.history.request_spec, bar_size_setting="1 day",
                                           what_to_show="ADJUSTED_LAST", format_date=1,
                                           timestamp_semantics="SIM_SESSION_CLOSE"),
                      request_dispatched_at_utc=bars[-1].timestamp.isoformat(), completed_at_utc=observed.isoformat())
    return TurnOfMonthReplayCandidate(opening.candidate, history), now


def _process(replay, now, mode=RunMode.SIM):
    return StrategyRunner().process(
        strategy_key=STRATEGY_KEY, watchlist=[replay, {"symbol": "AAPL"}], snapshots={}, mode=mode,
        session_label="RTH", session_phase="RTH_MID", timestamp_utc=now.isoformat(),
    )


def test_p17_research_measures_the_four_consecutive_trading_session_returns(turn_of_month, capsys):
    replay, now = turn_of_month
    measured = measure_turn_of_month(replay, assessed_at=now)
    assert measured.holding_sessions == ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03")
    assert measured.preceding_close == datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
    assert measured.final_close == datetime(2026, 12, 3, 21, tzinfo=timezone.utc)
    assert measured.adjusted_return == pytest.approx(.04)
    scaffold, = StrategyRunner().process(
        strategy_key=STRATEGY_KEY, watchlist=[{"symbol": "AAPL"}], snapshots={}, mode=RunMode.SIM,
        session_label="RTH", session_phase="RTH_MID", timestamp_utc=now.isoformat(),
    )
    assert scaffold.synthetic
    assert _process(replay, now) == []
    assert "[SEASONALITY][SIM_OBSERVATION] symbol=TEST con_id=42" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["half_day_wrong_close", "future_receipt", "early_request", "missing_day",
                                   "open_not_close", "unadjusted", "foreign_history", "no_coverage"])
def test_p17_refuses_unqualified_calendar_or_completed_window(turn_of_month, fault, monkeypatch, capsys):
    replay, now = turn_of_month
    history = replay.history
    bars = history.bars
    if fault == "half_day_wrong_close":
        history = replace(history, bars=(replace(bars[0], timestamp=bars[0].timestamp + timedelta(hours=3)), *bars[1:]))
    elif fault == "future_receipt":
        history = replace(history, completed_at_utc=(now + timedelta(seconds=1)).isoformat())
    elif fault == "early_request":
        history = replace(history, request_dispatched_at_utc=(bars[-1].timestamp - timedelta(seconds=1)).isoformat())
    elif fault == "missing_day":
        history = replace(history, bars=(*bars[:2], *bars[3:]))
    elif fault == "open_not_close":
        history = replace(history, bars=(*bars[:2], replace(bars[2], timestamp=bars[2].timestamp - timedelta(hours=6)), *bars[3:]))
    elif fault == "unadjusted":
        history = replace(history, request_spec=replace(history.request_spec, what_to_show="TRADES"))
    elif fault == "foreign_history":
        history = replace(history, dispatched_contract_identity=replace(history.contract_identity, con_id=72))
    else:
        configure_measured_replay(monkeypatch, STRATEGY_KEY, MARKET_SESSION_COVERAGE="")
    invalid = replace(replay, history=history)
    assert measure_turn_of_month(invalid, assessed_at=now) is None
    assert _process(invalid, now) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p17_completed_research_window_does_not_reach_non_sim_modes(turn_of_month, mode, capsys):
    replay, now = turn_of_month
    assert _process(replay, now, mode) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.fixture
def first_session_of_month(turn_of_month):
    replay, now = turn_of_month
    last_old_month, first_new_month = replay.history.bars[1:3]
    first_new_month = replace(first_new_month, open=101.25)
    history = replace(
        replay.history, bars=(last_old_month, first_new_month),
        request_dispatched_at_utc=first_new_month.timestamp.isoformat(),
        completed_at_utc=(first_new_month.timestamp + timedelta(seconds=1)).isoformat(),
    )
    return FirstSessionOfMonthReplayCandidate(replay.candidate, history), now


def test_p17_first_session_measures_adjusted_open_to_close_through_registered_runner(first_session_of_month, capsys):
    replay, now = first_session_of_month
    observation = measure_first_session_of_month(replay, assessed_at=now)
    assert observation.session == "2026-12-01"
    assert observation.opened_at == datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)
    assert observation.closed_at == datetime(2026, 12, 1, 21, tzinfo=timezone.utc)
    assert observation.adjusted_return == pytest.approx(102 / 101.25 - 1)
    assert _process(replay, now) == []
    assert "setup=FIRST_SESSION_OF_MONTH session=2026-12-01" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["later_session", "skipped_first", "premature_dispatch", "unadjusted"])
def test_p17_first_session_refuses_unqualified_data_without_scaffold_fallback(
        first_session_of_month, turn_of_month, capsys, fault,
):
    replay, now = first_session_of_month
    full_window, _ = turn_of_month
    if fault == "later_session":
        history = replace(full_window.history, bars=full_window.history.bars[2:4])
    elif fault == "skipped_first":
        history = replace(full_window.history, bars=(full_window.history[1], full_window.history[3]))
    elif fault == "premature_dispatch":
        dispatch = replay.history[-1].timestamp - timedelta(seconds=1)
        history = replace(replay.history, request_dispatched_at_utc=dispatch.isoformat())
    else:
        history = replace(replay.history, request_spec=replace(replay.history.request_spec, what_to_show="TRADES"))
    invalid = replace(replay, history=history)
    assert measure_first_session_of_month(invalid, assessed_at=now) is None
    assert _process(invalid, now) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p17_first_session_observations_are_sim_only(first_session_of_month, capsys, mode):
    replay, now = first_session_of_month
    assert _process(replay, now, mode) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.fixture
def holiday_reopening(turn_of_month):
    replay, now = turn_of_month
    reopened = replace(replay.history[0], open=100.25)
    preceding_close = replace(replay.history[0], timestamp=datetime(2026, 11, 25, 21, tzinfo=timezone.utc))
    history = replace(replay.history, bars=(preceding_close, reopened),
                      request_dispatched_at_utc=reopened.timestamp.isoformat(),
                      completed_at_utc=(reopened.timestamp + timedelta(seconds=1)).isoformat())
    return HolidayReopeningReplayCandidate(replay.candidate, history, date(2026, 11, 26)), now


def test_p17_post_holiday_reopening_records_the_reviewed_half_day(holiday_reopening, capsys):
    replay, now = holiday_reopening
    observation = measure_holiday_reopening(replay, assessed_at=now)
    assert observation.holiday == date(2026, 11, 26)
    assert observation.session == "2026-11-27"
    assert observation.opened_at == datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc)
    assert observation.closed_at == datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
    assert observation.adjusted_return == pytest.approx(100 / 100.25 - 1)
    assert _process(replay, now) == []
    assert "setup=POST_HOLIDAY_REOPENING holiday=2026-11-26 session=2026-11-27" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["wrong_holiday", "weekend", "full_close_instead_of_half_day", "skipped_reopen"])
def test_p17_post_holiday_reopening_refuses_an_unproven_calendar_window(
        holiday_reopening, turn_of_month, capsys, fault,
):
    replay, now = holiday_reopening
    history = replay.history
    if fault == "wrong_holiday":
        replay = replace(replay, holiday=date(2026, 11, 25))
    elif fault == "weekend":
        original, _ = turn_of_month
        replay = replace(replay, holiday=date(2026, 11, 28), history=replace(original.history, bars=original.history.bars[:2]))
    elif fault == "full_close_instead_of_half_day":
        bar = replace(history[-1], timestamp=history[-1].timestamp + timedelta(hours=3))
        replay = replace(replay, history=replace(history, bars=(history[0], bar),
                         request_dispatched_at_utc=bar.timestamp.isoformat(),
                         completed_at_utc=(bar.timestamp + timedelta(seconds=1)).isoformat()))
    else:
        original, _ = turn_of_month
        replay = replace(replay, history=replace(original.history, bars=(history[0], original.history[1])))
    assert measure_holiday_reopening(replay, assessed_at=now) is None
    assert _process(replay, now) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p17_post_holiday_reopening_is_only_available_to_sim(holiday_reopening, capsys, mode):
    replay, now = holiday_reopening
    assert _process(replay, now, mode) == []
    assert "[SEASONALITY][SIM_OBSERVATION]" not in capsys.readouterr().out
