from dataclasses import replace

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.power_hour.resumption import METHODS
from src.strategies.power_hour.strategy import PowerHourResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_p08_compression_methods import shape_history
from test_p08_flag_methods import flag_bars
from test_power_hour_replay import _replay, _run


def formation(method, side):
    if method == "MIDDAY_SQUEEZE_POWER_HOUR_RELEASE":
        return shape_history("BB_KELTNER_RELEASE", side)
    if method == "LATE_FAILED_OPPOSITE_EDGE_EXPANSION":
        raw = [(10.43,10.50,10.30,10.38,1000)] * 8 + [
            (10.35,10.38,10.10,10.14,1300),(10.15,10.87,10.10,10.84,1800)]
        rows = [Candle(*r) for r in raw]
        return rows if side == "LONG" else [Candle(24-b.open,24-b.low,24-b.high,24-b.close,b.volume) for b in rows]
    underlying = {
        "LATE_PARALLEL_FLAG": "BULL_FLAG_BREAK" if side == "LONG" else "BEAR_FLAG_BREAK",
        "LATE_TIGHT_SHELF": "TIGHT_SHELF_FLAG_BREAK",
        "LATE_CONVERGING_PENNANT": "CONTRACTING_PENNANT_BREAK",
        "LATE_MEASURED_SECOND_LEG": "FLAG_MEASURED_SECOND_LEG",
    }
    if method in underlying:
        return flag_bars(underlying[method], side)
    ref = [Candle(10.2, 10.3, 10.1, 10.21, 1000)]*8
    if method == "LATE_FIRST_PULLBACK":
        raw = [(10.22,10.55,10.2,10.52,1500), (10.51,10.95,10.45,10.91,1800),
               (10.9,10.92,10.7,10.75,750), (10.77,11.02,10.74,10.95,1600)]
    else:
        raw = [(10.25,10.90,10.18,10.39,1500), (10.39,10.43,10.30,10.33,1200),
               (10.23,10.25,10.11,10.14,800), (10.17,10.31,10.15,10.29,1600)]
    rows = ref + [Candle(*r) for r in raw]
    return rows if side == "LONG" else [Candle(24-b.open,24-b.low,24-b.high,24-b.close,b.volume) for b in rows]


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG","SHORT"])
def test_resumption_trades_and_rejects_weak_volume(measured_opening, monkeypatch, method, side):
    entry, quote, now, _ = _replay(measured_opening, monkeypatch, minutes_before_close=60 if method == "MIDDAY_SQUEEZE_POWER_HOUR_RELEASE" else 30)
    rows = formation(method, side)
    original = entry.history.bars
    prefix = original[:-len(rows)]
    if side == "SHORT":
        prefix = tuple(replace(b,open=24-b.open,high=24-b.low,low=24-b.high,close=24-b.close) for b in prefix)
    bars = prefix + tuple(replace(b, timestamp=source.timestamp) for b,source in zip(rows,original[-len(rows):]))
    case = PowerHourResearchCandidate(entry.candidate,replace(entry.history,bars=bars),
                                      .75,entry.maximum_hold,8,method,side)
    price=bars[-1].close
    quote=replace(quote,last=price,bid=price-.005,ask=price+.005)
    intent, = _run(StrategyRunner(),case,quote,now)
    assert intent.direction == side and (intent.setup_family_id,intent.trigger_id) == METHODS[method]
    muted=replace(case,history=replace(case.history,bars=(*bars[:-1],replace(bars[-1],volume=100))))
    assert _run(StrategyRunner(),muted,quote,now) == []
