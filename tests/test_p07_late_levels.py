from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.power_hour.levels import METHODS, detect
from test_opening_drive_strategy_modes import measured_opening
from test_power_hour_replay import _replay, _run


def _case(measured_opening, monkeypatch, method, side, early=False):
    from src.strategies.power_hour.strategy import PowerHourResearchCandidate

    base, quote, _, close = _replay(measured_opening, monkeypatch, early_close=early,
                                    minutes_before_close=38)
    start = base.history[0].timestamp
    offset = (close - timedelta(hours=1) - start) // timedelta(minutes=1)
    count = offset + 22
    ordinary = (10.5, 10.64, 10.38, 10.52, 1000)
    # A range can be well-established without each intervening bar being wide.
    rows = [ordinary] * count
    for i in [0, 2, offset-50, offset-30, offset-5, offset-3, offset, offset+2, count-5, count-3]:
        rows[i] = (10.50, 11., 10., 10.53, 980)
    if method == "LATE_BOUNDARY_PRESSURE":
        rows += [(10.65, 10.96, 10.3, 10.74, 1000), (10.75, 10.98, 10.49, 10.85, 1000),
                 (10.85, 10.99, 10.63, 10.92, 1000)]
    rows += [(10.67, 11.48, 10.65, 11.41, 2200)]
    if method == "LATE_BREAK_AND_HOLD":
        rows += [(11.25, 11.56, 11.12, 11.53, 1200)]
    if method == "LATE_BREAK_AND_RETEST":
        rows += [(11.03, 11.21, 10.99, 11.16, 1200)]
    if side == "SHORT":
        rows = [(21-o,21-l,21-h,21-c,v) for o,h,l,c,v in rows]
    bars = tuple(Candle(*row, start+timedelta(minutes=i)) for i,row in enumerate(rows))
    now = bars[-1].timestamp + timedelta(minutes=1,seconds=2)
    history = replace(base.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote,last=bars[-1].close,bid=bars[-1].close-.005,ask=bars[-1].close+.005,
                    asof_utc=now,market_timestamp_utc=now-timedelta(seconds=1))
    row = PowerHourResearchCandidate(base.candidate,history,.5,base.maximum_hold,6,method,side)
    if method == "PREVIOUS_SESSION_EXTREME_BREAK":
        prev = covered_regular_session_window(now).previous_close
        receipt = replace(history,bars=(Candle(10.4,11.,10.,10.5,120000,prev),),request_id=history.request_id+1,
                          request_spec=replace(history.request_spec,duration_str="1 D",bar_size_setting="1 day",
                                               format_date=1,timestamp_semantics="SIM_SESSION_CLOSE"),
                          request_dispatched_at_utc=(start-timedelta(seconds=10)).isoformat(),
                          completed_at_utc=(start-timedelta(seconds=9)).isoformat())
        row = replace(row, previous_history=receipt)
    return row,quote,now


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_normal_runner_late_level(measured_opening, monkeypatch, method, side):
    row, quote, now = _case(measured_opening,monkeypatch,method,side)
    intent, = _run(StrategyRunner(),row,quote,now)
    assert intent.direction == side
    assert intent.trigger_id == ("XL_RANGE_BREAK" if side == "SHORT" and method == "LATE_SESSION_EXTREME_BREAK"
                                  else METHODS[method][1])


@pytest.mark.parametrize("method", ["POWER_HOUR_OPENING_FIVE_BREAK", "PRE_POWER_HOUR_BALANCE_BREAK"])
def test_reference_moves_with_early_close_and_rejects_spent_level(measured_opening,monkeypatch,method):
    row,quote,now = _case(measured_opening,monkeypatch,method,"LONG",early=True)
    assert len(_run(StrategyRunner(),row,quote,now)) == 1
    bars = list(row.history)
    bars[-2] = replace(bars[-2],high=11.2,close=11.1)
    assert detect(method,"LONG",bars,row,now) is None


@pytest.mark.parametrize("method", sorted(METHODS))
def test_late_expansion_needs_volume(measured_opening,monkeypatch,method):
    row,_,now = _case(measured_opening,monkeypatch,method,"LONG")
    assert detect(method,"LONG",[replace(b,volume=1000) for b in row.history],row,now) is None


@pytest.mark.parametrize("fault", ["absent", "late", "foreign", "wrong_day"])
def test_previous_session_break_requires_observable_matched_history(measured_opening,monkeypatch,fault):
    row, quote, now = _case(measured_opening,monkeypatch,"PREVIOUS_SESSION_EXTREME_BREAK","LONG")
    prior = row.previous_history
    if fault == "absent":
        prior = None
    elif fault == "late":
        prior = replace(prior,completed_at_utc=now.isoformat())
    elif fault == "foreign":
        prior = replace(prior,contract_identity=replace(prior.contract_identity,symbol="FOREIGN"))
    else:
        prior = replace(prior,bars=(replace(prior[0],timestamp=prior[0].timestamp-timedelta(days=1)),))
    assert _run(StrategyRunner(),replace(row,previous_history=prior),quote,now) == []
