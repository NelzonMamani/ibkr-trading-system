from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.strategies.volatility_expansion.strategy import ExpansionDiscoveryCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_opening_drive_strategy_modes import measured_opening
from test_p08_impulse_methods import _case
from test_volatility_expansion_replay import _dispatch, expansion_evidence


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_discovery_uses_observations_and_suppresses_duplicate(expansion_evidence, side):
    case, quote, now = _case(expansion_evidence, "PARTICIPATION_IMPULSE", side)
    discovery = ExpansionDiscoveryCandidate(case.candidate, case.history, case.target_r, case.maximum_hold,
                                            case.baseline_bars)
    runner = StrategyRunner()
    intent, = _dispatch(runner, discovery, quote, now)
    assert intent.direction == side
    assert "PARTICIPATION_IMPULSE" in intent.setup_metadata["qualifying_choices"]
    assert intent.entry_price == (quote.ask if side == "LONG" else quote.bid)
    assert _dispatch(runner, discovery, quote, now) == []
    assert _dispatch(StrategyRunner(), discovery, quote, now, mode=RunMode.PAPER) == []


@pytest.mark.parametrize("fault", ["wrong_quote", "short_duration", "future_history", "empty_method", "invalid_side"])
def test_expansion_requires_bound_observations(expansion_evidence, fault):
    case, quote, now = _case(expansion_evidence, "PARTICIPATION_IMPULSE", "LONG")
    if fault == "wrong_quote":
        quote = replace(quote, con_id=quote.con_id + 1)
    if fault == "short_duration":
        case = replace(case, history=replace(case.history, request_spec=replace(case.history.request_spec,
                                                                                duration_str="1 S")))
    if fault == "future_history":
        case = replace(case, history=replace(case.history, completed_at_utc=(now+timedelta(days=1)).isoformat()))
    if fault == "empty_method":
        case = replace(case, method="")
    if fault == "invalid_side":
        case = replace(case, side="BUY")
    assert _dispatch(StrategyRunner(), case, quote, now) == []
