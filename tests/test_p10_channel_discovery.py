from dataclasses import replace
import pytest
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.support_resistance_channel.strategy import ChannelDiscoveryCandidate
from test_p10_boundary_runtime import boundary_runtime_case
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import measured_channel, _dispatch


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_discovery_works_from_session_without_manual_method_or_geometry(measured_channel, side):
    chosen, quote, now = boundary_runtime_case(measured_channel, "BOUNDARY_REJECTION", side)
    discovery = ChannelDiscoveryCandidate(chosen.candidate, chosen.history, chosen.target_r, chosen.maximum_hold)
    runner = StrategyRunner()
    intent, = _dispatch(runner, discovery, quote, now)
    assert intent.direction == side
    assert ("HORIZONTAL", "BOUNDARY_REJECTION") in intent.setup_metadata["qualifying_choices"]
    assert not _dispatch(runner, discovery, quote, now)
    assert not _dispatch(StrategyRunner(), discovery, replace(quote, con_id=55), now)
