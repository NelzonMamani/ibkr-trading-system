from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.volatility_expansion.flags import METHODS
from src.strategies.volatility_expansion.strategy import ExpansionResearchCandidate
from test_p08_flag_methods import CASES, flag_bars
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_replay import _dispatch, expansion_evidence


@pytest.mark.parametrize("method,side", CASES)
def test_flag_expansion_uses_normal_strategy_runner(expansion_evidence, method, side):
    row, quote, _ = expansion_evidence
    start = row.history.bars[0].timestamp
    bars = tuple(replace(bar,timestamp=start+timedelta(minutes=i))
                 for i,bar in enumerate(flag_bars(method,side)))
    now = bars[-1].timestamp + timedelta(minutes=1,seconds=2)
    history = replace(row.history,bars=bars,request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote,last=bars[-1].close,bid=bars[-1].close-.005,ask=bars[-1].close+.005,
                    asof_utc=now,market_timestamp_utc=now-timedelta(seconds=1))
    candidate = ExpansionResearchCandidate(row.candidate,history,1.0,row.maximum_hold,8,method,side)
    intent, = _dispatch(StrategyRunner(),candidate,quote,now)
    assert intent.direction == side
    assert (intent.setup_family_id,intent.trigger_id) == METHODS[method]
