from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.volatility_expansion.impulse import METHODS
from src.strategies.volatility_expansion.strategy import ExpansionResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_replay import _dispatch, expansion_evidence


CASES = {
    "PARTICIPATION_IMPULSE": [(10.45, 10.96, 10.42, 10.92, 1750)],
    "OUTSIDE_BAR_EXPANSION": [(10.32, 10.88, 10.25, 10.85, 1650)],
    "TWO_BAR_ACCELERATION": [(10.44, 10.70, 10.40, 10.67, 1400), (10.64, 11.,10.62,10.97,1700)],
    "FAILED_OPPOSITE_BREAK_EXPANSION": [(10.35,10.38,10.10,10.14,1300),(10.15,10.87,10.10,10.84,1800)],
    "INTRADAY_BREAKAWAY_GAP_HOLD": [(10.56,10.82,10.54,10.78,1700),(10.75,10.96,10.69,10.93,1300)],
    "OVERNIGHT_FULL_GAP_EXTENSION": [(10.45, 10.92, 10.41, 10.88, 1650)],
}


def _case(evidence, method, side):
    opening, quote, _ = evidence
    start = opening.history[0].timestamp
    formation = [(10.43,10.50,10.30,10.38,1000)] * 8
    rows = formation + CASES[method]
    if side == "SHORT":
        rows = [(22-o,22-low,22-high,22-c,v) for o,high,low,c,v in rows]
    bars = tuple(Candle(*row, start+timedelta(minutes=i)) for i,row in enumerate(rows))
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    hist = replace(opening.history, bars=bars,
                   request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(), completed_at_utc=now.isoformat())
    previous_history = None
    if method == "OVERNIGHT_FULL_GAP_EXTENSION":
        daily = (10.,10.2,9.3,9.9) if side == "LONG" else (12.,12.7,11.8,12.1)
        previous = covered_regular_session_window(now).previous_close
        observed = start-timedelta(minutes=2)
        previous_history = replace(hist, bars=(Candle(*daily, 12000, previous),), request_id=hist.request_id+1,
                     request_spec=replace(hist.request_spec, duration_str="1 D", bar_size_setting="1 day",
                                          format_date=1, timestamp_semantics="SIM_SESSION_CLOSE"),
                     request_dispatched_at_utc=(observed-timedelta(seconds=1)).isoformat(), completed_at_utc=observed.isoformat())
    row = ExpansionResearchCandidate(opening.candidate,hist,1.,timedelta(minutes=5),8,method,side,previous_history)
    last = bars[-1].close
    quote = replace(quote, last=last, bid=last-.005, ask=last+.005,
                    market_timestamp_utc=now-timedelta(seconds=1), asof_utc=now)
    return row,quote,now


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_normal_runner_selects_impulse_structure(expansion_evidence, method, side):
    row, quote, now = _case(expansion_evidence,method,side)
    intent, = _dispatch(StrategyRunner(),row,quote,now)
    assert intent.direction == side
    assert (intent.setup_family_id,intent.trigger_id) == METHODS[method]


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_failed_expansion_close_rejects(expansion_evidence, method, side):
    row, quote, now = _case(expansion_evidence,method,side)
    last = row.history[-1]
    failed = replace(last, close=last.low if side == "LONG" else last.high)
    row = replace(row, history=replace(row.history, bars=(*row.history.bars[:-1],failed)))
    assert not _dispatch(StrategyRunner(),row,quote,now)


@pytest.mark.parametrize("fault", ["absent","stale","future","wrong_symbol","gap_filled"])
def test_full_gap_requires_dated_unfilled_prior_session(expansion_evidence, fault):
    row, quote, now = _case(expansion_evidence,"OVERNIGHT_FULL_GAP_EXTENSION","LONG")
    prior = row.previous_history
    if fault == "absent":
        prior = None
    elif fault == "stale":
        prior = replace(prior,bars=(replace(prior[0],timestamp=prior[0].timestamp-timedelta(days=1)),))
    elif fault == "future":
        prior = replace(prior,completed_at_utc=now.isoformat())
    elif fault == "wrong_symbol":
        prior = replace(prior,contract_identity=replace(prior.contract_identity,symbol="FOREIGN"))
    else:
        prior = replace(prior,bars=(replace(prior[0],high=10.4),))
    assert not _dispatch(StrategyRunner(),replace(row,previous_history=prior),quote,now)
