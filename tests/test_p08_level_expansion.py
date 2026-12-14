from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.levels import METHODS, detect
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_replay import _dispatch, expansion_evidence, measured_expansion


def _case(base, method, side):
    from src.strategies.volatility_expansion.strategy import ExpansionResearchCandidate

    original, quote, _ = base
    count = {"OPENING_FIVE_MINUTE_EXPANSION": 7, "INITIAL_BALANCE_EXPANSION": 60,
             "DONCHIAN_TWENTY_BAR_EXPANSION": 21, "KELTNER_OUTER_BAND_EXPANSION": 30}.get(method, 14)
    rows = [(10.5, 10.64, 10.38, 10.52, 1000)] * count
    rows[0] = (10.4, 10.60, 10., 10.45, 1000)
    rows[1] = (10.55, 11., 10.48, 10.56, 1000)
    rows[2] = (10.4, 10.60, 10., 10.45, 1000)
    rows[3] = (10.55, 11., 10.48, 10.56, 1000)
    # Keep both rails within the selected lookback, except for session-only levels.
    if method not in ("OPENING_FIVE_MINUTE_EXPANSION", "INITIAL_BALANCE_EXPANSION"):
        rows[-5] = rows[2]
        rows[-4] = rows[3]
    if method == "PROGRESSIVE_PRESSURE_EXPANSION":
        rows += [(10.65, 10.96, 10.3, 10.74, 1000), (10.75, 10.98, 10.49, 10.85, 1000),
                 (10.85, 10.99, 10.63, 10.92, 1000)]
    rows += [(10.73, 11.28, 10.68, 11.23, 2200)]
    if method == "EXPANSION_BREAK_AND_HOLD":
        rows += [(11.21, 11.37, 11.12, 11.31, 1200)]
    if method == "EXPANSION_BREAK_AND_RETEST":
        rows += [(11.03, 11.21, 10.99, 11.16, 1200)]
    if side == "SHORT":
        rows = [(21-o, 21-l, 21-h, 21-c, v) for o,h,l,c,v in rows]
    opened = original.history[0].timestamp
    bars = tuple(Candle(*row, opened+timedelta(minutes=i)) for i,row in enumerate(rows))
    now = bars[-1].timestamp + timedelta(minutes=1,seconds=2)
    hist = replace(original.history, bars=bars,
                   request_spec=replace(original.history.request_spec, duration_str=f"{(len(bars)+1)*60} S"),
                   request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(), completed_at_utc=now.isoformat())
    quote = replace(quote, last=bars[-1].close, bid=bars[-1].close-.005, ask=bars[-1].close+.005,
                    asof_utc=now,market_timestamp_utc=now-timedelta(seconds=1))
    row = ExpansionResearchCandidate(original.candidate,hist,1.,timedelta(minutes=5),6,method,side)
    return row,quote,now


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG","SHORT"])
def test_observed_levels_trade_through_registered_expansion_runner(measured_expansion, method, side):
    entry,quote,now = _case(measured_expansion,method,side)
    intent, = _dispatch(StrategyRunner(),entry,quote,now)
    assert (intent.setup_family_id,intent.trigger_id) == METHODS[method]
    assert intent.direction == side


@pytest.mark.parametrize("method", sorted(METHODS))
def test_no_expansion_without_participation(measured_expansion, method):
    entry,quote,now = _case(measured_expansion,method,"LONG")
    bars = [replace(b,volume=1000) for b in entry.history]
    assert detect(method,"LONG",bars,entry,now) is None


@pytest.mark.parametrize("method,minimum", [("INITIAL_BALANCE_EXPANSION",60),("DONCHIAN_TWENTY_BAR_EXPANSION",20)])
def test_full_reference_required(measured_expansion,method,minimum):
    entry,_,now = _case(measured_expansion,method,"LONG")
    assert detect(method,"LONG",list(entry.history)[:minimum-1]+[entry.history[-1]],entry,now) is None


def test_keltner_requires_band_clearance_beyond_local_high(measured_expansion):
    method = "KELTNER_OUTER_BAND_EXPANSION"
    entry, _, now = _case(measured_expansion, method, "LONG")
    bars = list(entry.history)
    # Older wide prints widen Wilder ATR while the recent reference remains fixed.
    for i in range(len(bars) - 7):
        bars[i] = replace(bars[i], high=11.8, low=9.6)
    assert bars[-1].close > max(b.high for b in bars[-7:-1])
    assert detect(method, "LONG", bars, entry, now) is None
