from src.strategies.time_based_seasonality.demo import synthetic_demo


def test_seasonal_replay_end_to_end():
    result = synthetic_demo()
    assert result == {
        "evidence": "SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE",
        "broker_orders": 0,
        "setup": "SF_TIME_BASED_SEASONALITY",
        "shares_entered": 10,
        "remaining_shares": 0,
        "exit_reason": "STOP",
        "net_pnl": -9.3,
    }


from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.strategies.time_based_seasonality.intraday_clock import ClockPrice
from src.strategies.time_based_seasonality.strategy import TimeBasedSeasonalityStrategy
from src.strategies.time_based_seasonality.demo import synthetic_inputs


def dispatch(strategy, candidates, quote, mode=RunMode.SIM):
    return strategy.process_watchlist(watchlist=candidates, snapshots={quote.symbol: quote},
                                      session_label="RTH", timestamp_utc=quote.asof_utc.isoformat(),
                                      mode=mode, session_phase="RTH_OPEN")


def family_candidate(family):
    row, quote = synthetic_inputs()
    now = quote.asof_utc
    confirmation = replace(row.confirmation, family=family)
    if family == "SF_DAILY_TREND_PULLBACK":
        dates = [now-timedelta(days=i) for i in range(40,0,-1)
                 if (now-timedelta(days=i)).weekday() < 5][-21:]
        marks = tuple(ClockPrice(row.con_id, d, d, p) for d,p in zip(dates,[99.]*20+[98.]))
        confirmation = replace(confirmation, marks=marks)
    elif family == "SF_MACRO_REGIME_SHIFT":
        marks = tuple(ClockPrice(202, now-timedelta(minutes=22-i), now-timedelta(minutes=22-i), p)
                      for i,p in enumerate([99.]*21+[100.]))
        confirmation = replace(confirmation, benchmark=marks, benchmark_id=202)
    key = f"{family}/WEEKDAY:0"
    return replace(row, confirmation=confirmation, study=replace(row.study,variant=key)), quote


@pytest.mark.parametrize("family,trigger",[
    ("SF_DAILY_TREND_PULLBACK", "XL_EMA_RECLAIM"),
    ("SF_MACRO_REGIME_SHIFT", "XL_MEASURED_MOVE"),
])
def test_family_activates_and_suppresses_duplicate(family,trigger):
    row, quote = family_candidate(family)
    strategy = TimeBasedSeasonalityStrategy()
    signals = dispatch(strategy, [row,row], quote)
    assert [(s.setup_family_id,s.trigger_id) for s in signals] == [(family,trigger)]
    assert dispatch(strategy, [row], quote) == []


def test_overlapping_decisions_are_deterministic_in_both_input_orders():
    base, quote = synthetic_inputs()
    daily, _ = family_candidate("SF_DAILY_TREND_PULLBACK")
    for rows in ([base,daily],[daily,base]):
        signals = dispatch(TimeBasedSeasonalityStrategy(),rows,quote)
        assert [s.setup_family_id for s in signals] == ["SF_DAILY_TREND_PULLBACK"]


@pytest.mark.parametrize("mode",[RunMode.READ_ONLY,RunMode.PAPER,RunMode.LIVE])
def test_non_sim_modes_never_emit(mode):
    row, quote = synthetic_inputs()
    assert dispatch(TimeBasedSeasonalityStrategy(),[row],quote,mode) == []


def test_missing_future_and_wrong_scope_receipts_fail_closed():
    row, quote = synthetic_inputs()
    strategy = TimeBasedSeasonalityStrategy()
    future = replace(row.confirmation.marks[-1], known_at=quote.asof_utc+timedelta(seconds=1))
    invalid = [
        replace(row,confirmation=replace(row.confirmation,marks=())),
        replace(row,confirmation=replace(row.confirmation,marks=(*row.confirmation.marks[:-1],future))),
        replace(row,study=replace(row.study,con_id=row.con_id+1)),
        replace(row,study=replace(row.study,variant="OTHER/WEEKDAY:0")),
    ]
    assert dispatch(strategy,invalid,quote) == []
