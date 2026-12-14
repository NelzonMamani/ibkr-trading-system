from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.power_hour.strategy import PowerHourResearchCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_power_hour_replay import _replay, _run


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("fault", [None, "no_relative_surge", "missing_minute", "late", "wrong_contract"])
def test_same_clock_surge_through_runner(measured_opening, monkeypatch, side, fault):
    original, quote, now, close = _replay(measured_opening, monkeypatch, minutes_before_close=40)
    configure_measured_replay(monkeypatch, "power_hour",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-09","2026-11-13")))
    bars = list(original.history.bars)
    for i in (-3,-2):
        bars[i] = replace(bars[i],volume=1600)
    b = bars[-1]
    bars[-1] = Candle(10.295,10.36,10.29,10.34,1800,b.timestamp)
    if side == "SHORT":
        bars = [Candle(20-b.open,20-b.low,20-b.high,20-b.close,b.volume,b.timestamp) for b in bars]
    old = close-timedelta(days=1)
    past = tuple(Candle(10.2,10.3,10.1,10.2,2000 if fault == "no_relative_surge" else 900,
                        old-timedelta(minutes=390-i)) for i in range(390))
    history = replace(original.history, bars=tuple(bars))
    prev = replace(history, request_id=history.request_id+1, bars=past[:-1] if fault=="missing_minute" else past,
                   request_dispatched_at_utc=old.isoformat(), completed_at_utc=(now if fault=="late" else old).isoformat(),
                   request_spec=replace(history.request_spec, use_rth=1))
    if fault=="wrong_contract":
        prev=replace(prev,contract_identity=replace(prev.contract_identity,con_id=original.candidate.con_id+1))
    row = PowerHourResearchCandidate(original.candidate,history,1.,original.maximum_hold,8,
                                    "SAME_CLOCK_VOLUME_BREAK",side,previous_history=prev)
    p = bars[-1].close
    quote = replace(quote,last=p,bid=p-.005,ask=p+.005)
    intents = _run(StrategyRunner(),row,quote,now)
    if fault:
        assert intents == []
    else:
        intent, = intents
        assert intent.direction == side and intent.setup_family_id == "SF_POWER_HOUR_EXPANSION"
