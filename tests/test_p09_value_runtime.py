from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.range_bound_fade.strategy import RangeFadeResearchCandidate
from src.strategies.range_bound_fade.value import VALUE_FAMILIES, VALUE_METHODS
from test_p09_value_methods import value_fixture
from test_opening_drive_strategy_modes import measured_opening
from test_range_bound_fade_replay import _dispatch, measured_fade


@pytest.mark.parametrize("method", sorted(VALUE_METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_value_reactions_route_to_expected_family(measured_fade, method, side):
    replay, _, quote, _ = measured_fade
    bars, _, profile = value_fixture(method, side, replay.history.bars[0].timestamp)
    now = bars[-1].timestamp + timedelta(minutes=1,seconds=2)
    history = replace(replay.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    profile = replace(profile,symbol=replay.symbol,con_id=replay.candidate.con_id) if method.startswith("PROFILE_") else None
    row = RangeFadeResearchCandidate(replay.candidate,history,.001,replay.maximum_hold,20,method,side,profile)
    price = bars[-1].close
    quote = replace(quote, last=price, bid=price-.001,ask=price+.001,asof_utc=now,
                    market_timestamp_utc=now-timedelta(seconds=1))
    if profile:
        assert not _dispatch(StrategyRunner(),replace(row,profile=replace(profile,symbol="FOREIGN")),quote,now)
    intent, = _dispatch(StrategyRunner(),row,quote,now)
    assert (intent.direction,intent.setup_family_id) == (side, VALUE_FAMILIES[method])
