from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.power_hour.momentum import METHODS, SPY_CON_ID
from src.strategies.power_hour.strategy import PowerHourResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_power_hour_replay import _replay, _run


def momentum_case(measured_opening, monkeypatch, method, side, early=False):
    base, quote, now, _ = _replay(measured_opening, monkeypatch, early_close=early, minutes_before_close=27)
    original = base.history.bars
    rows = []
    for i, b in enumerate(original):
        c = 10.10 if i < 30 else 10.18
        if len(original)-31 <= i < len(original)-11:
            c = 10.09
        if len(original)-11 <= i < len(original)-1:
            c = 10.2 + .02*(i-(len(original)-11))
        vol = 1700 if i >= len(original)-11 else 1000
        low = 10.10 if i in (len(original)-10,len(original)-6) else c-.025
        rows.append(Candle(c-.01,c+.025,low,c,vol,b.timestamp))
    rows[0] = replace(rows[0],open=10.00,low=9.99)
    rows[-1] = replace(rows[-1],open=10.39,high=10.46,low=10.37,close=10.45,volume=2400)
    if side == "SHORT":
        rows = [Candle(21-b.open,21-b.low,21-b.high,21-b.close,b.volume,b.timestamp) for b in rows]
    asset = base.candidate
    identity = base.history.contract_identity
    if method == "SPY_FIRST_HALF_HOUR_TO_CLOSE":
        asset = replace(asset,symbol="SPY",con_id=SPY_CON_ID)
        identity = replace(identity,symbol="SPY",con_id=SPY_CON_ID)
    hist = replace(base.history,bars=tuple(rows),contract_identity=identity,dispatched_contract_identity=identity)
    window = covered_regular_session_window(now)
    received = rows[0].timestamp-timedelta(minutes=2)
    prior = replace(hist,bars=(Candle(10.2,11.3,9.7,9.99 if side=="LONG" else 11.01,10000,window.previous_close),),
                    request_id=hist.request_id+2, request_dispatched_at_utc=(received-timedelta(seconds=1)).isoformat(),
                    completed_at_utc=received.isoformat(),
                    request_spec=replace(hist.request_spec,format_date=1,bar_size_setting="1 day",timestamp_semantics="SIM_SESSION_CLOSE"))
    spy_id = replace(identity,symbol="SPY",con_id=SPY_CON_ID)
    bench = []
    for i, b in enumerate(rows):
        last = 100. if i < len(rows)-20 else 100.3 if side=="LONG" else 99.7
        bench.append(Candle(last,last+.1,last-.1,last,1000,b.timestamp))
    benchmark = replace(hist,bars=tuple(bench),request_id=hist.request_id+1,contract_identity=spy_id,
                        dispatched_contract_identity=spy_id)
    row = PowerHourResearchCandidate(asset,hist,1.,base.maximum_hold,8,method,side,
                                     benchmark_history=benchmark,previous_history=prior)
    last = rows[-1].close
    quote = replace(quote,symbol=asset.symbol,con_id=asset.con_id,last=last,bid=last-.005,ask=last+.005)
    return row,quote,now


@pytest.mark.parametrize("side",["LONG","SHORT"])
@pytest.mark.parametrize("method",sorted(METHODS))
def test_late_momentum_through_normal_runner(measured_opening,monkeypatch,method,side):
    row,quote,now = momentum_case(measured_opening,monkeypatch,method,side)
    intent, = _run(StrategyRunner(),row,quote,now)
    assert (intent.direction,intent.setup_family_id,intent.trigger_id) == (side,*METHODS[method])


@pytest.mark.parametrize("fault",["missing","foreign","aliased_request","late","wrong_minute","self","contrary"])
def test_relative_leadership_demands_independent_price_evidence(measured_opening,monkeypatch,fault):
    row,quote,now = momentum_case(measured_opening,monkeypatch,"SPY_RELATIVE_LEADERSHIP","LONG")
    bench = row.benchmark_history
    if fault == "missing":
        bench = None
    elif fault == "foreign":
        bench = replace(bench,contract_identity=replace(bench.contract_identity,symbol="QQQ"))
    elif fault == "aliased_request":
        bench = replace(bench,request_id=row.history.request_id)
    elif fault == "late":
        bench = replace(bench,completed_at_utc=(now+timedelta(seconds=1)).isoformat())
    elif fault == "wrong_minute":
        bench = replace(bench,bars=bench.bars[1:])
    elif fault == "self":
        row = replace(row,candidate=replace(row.candidate,symbol="SPY",con_id=SPY_CON_ID))
    else:
        modified = list(bench.bars)
        b = modified[-2]
        modified[-2] = replace(b,open=107.,high=107.2,low=106.9,close=107.)
        bench = replace(bench,bars=tuple(modified))
    assert not _run(StrategyRunner(),replace(row,benchmark_history=bench),quote,now)


@pytest.mark.parametrize("fault",["late_prior","wrong_session","stale_price","wrong_symbol"])
def test_market_opening_return_requires_prior_close(measured_opening,monkeypatch,fault):
    row,quote,now = momentum_case(measured_opening,monkeypatch,"SPY_FIRST_HALF_HOUR_TO_CLOSE","LONG")
    prior = row.previous_history
    if fault == "late_prior":
        prior = replace(prior,completed_at_utc=now.isoformat())
    elif fault == "wrong_session":
        prior = replace(prior,bars=(replace(prior[0],timestamp=prior[0].timestamp-timedelta(days=1)),))
    elif fault == "stale_price":
        prior = replace(prior,bars=(replace(prior[0],close=10.2),))
    else:
        prior = replace(prior,dispatched_contract_identity=replace(prior.contract_identity,symbol="QQQ"))
    assert not _run(StrategyRunner(),replace(row,previous_history=prior),quote,now)


def test_opening_carry_on_exchange_half_day(measured_opening,monkeypatch):
    row,quote,now = momentum_case(measured_opening,monkeypatch,"OPENING_MOMENTUM_CARRY","LONG",early=True)
    intent, = _run(StrategyRunner(),row,quote,now)
    assert intent.direction == "LONG"
