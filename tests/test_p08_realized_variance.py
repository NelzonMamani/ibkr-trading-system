from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.strategy import ExpansionResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_replay import _dispatch, expansion_evidence


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("fault", [None, "isolated_jump", "no_volume", "break_already_happened", "target_already_touched", "zero_baseline"])
def test_variance_transition_enters_only_after_sustained_directional_widening(expansion_evidence, side, fault):
    opening, quote, _ = expansion_evidence
    formation = [Candle(10, 10.35, 9.65, 10 if fault == "zero_baseline" else c, 1000)
                 for c in (10.01, 9.99)*4]
    burst = [Candle(10,10.14,9.99,10.11,1150), Candle(10.11,10.28,10.10,10.25,1200),
             Candle(10.25,10.41,10.24,10.39,1500)]
    if fault == "isolated_jump":
        burst[:2] = [Candle(10,10.04,9.99,10.01,1150), Candle(10.01,10.06,10,10.03,1200)]
    if fault == "target_already_touched":
        burst[-1] = replace(burst[-1], high=11.2)
    if fault == "no_volume":
        burst[-1] = replace(burst[-1], volume=800)
    if fault == "break_already_happened":
        burst[1] = replace(burst[1], high=10.38, close=10.36)
    bars = formation + burst
    if side == "SHORT":
        bars = [Candle(20-b.open, 20-b.low, 20-b.high, 20-b.close, b.volume) for b in bars]
    start = opening.history.bars[0].timestamp
    bars = tuple(replace(b,timestamp=start+timedelta(minutes=i)) for i,b in enumerate(bars))
    now = start + timedelta(minutes=len(bars),seconds=2)
    history = replace(opening.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    row = ExpansionResearchCandidate(opening.candidate, history, 1., opening.maximum_hold,
                                    len(formation), "REALIZED_VARIANCE_REGIME_BREAK", side)
    p = bars[-1].close
    quote = replace(quote,last=p,bid=p-.005,ask=p+.005,asof_utc=now,market_timestamp_utc=now-timedelta(seconds=1))
    intents = _dispatch(StrategyRunner(), row, quote, now)
    if fault:
        assert intents == []
    else:
        intent, = intents
        assert intent.direction == side and intent.setup_family_id == "SF_VOLATILITY_EXPANSION"
