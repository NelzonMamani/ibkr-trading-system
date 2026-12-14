from dataclasses import replace

import pytest

from src.config.runtime_config import RunMode
from src.strategies.range_bound_fade.strategy import RangeFadeDiscoveryCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_p09_edge_runner import edge_case
from test_opening_drive_strategy_modes import measured_opening
from test_range_bound_fade_replay import measured_fade, _dispatch


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_discovery_chooses_one_supported_fade_from_observations(measured_fade, side):
    case, quote, now, _ = edge_case(measured_fade, "WICK_SWEEP_RECLAIM", side)
    row = RangeFadeDiscoveryCandidate(case.candidate, case.history, case.target_r, case.maximum_hold,
                                     case.baseline_bars)
    for mode in (RunMode.READ_ONLY, RunMode.PAPER, RunMode.LIVE):
        assert not _dispatch(StrategyRunner(), row, quote, now, mode=mode)
    runner = StrategyRunner()
    idea, = _dispatch(runner, row, quote, now)
    assert idea.direction == side and "WICK_SWEEP_RECLAIM" in idea.setup_metadata["qualifying_choices"]
    assert idea.setup_metadata["range_method"] in idea.setup_metadata["qualifying_choices"]
    assert not _dispatch(runner, row, quote, now)
    assert not _dispatch(StrategyRunner(), row, replace(quote, bid=None), now)


def test_discovery_rejects_bars_exceeding_request_duration(measured_fade):
    row, quote, now, _ = edge_case(measured_fade, "WICK_SWEEP_RECLAIM", "LONG")
    short_request = replace(row.history.request_spec, duration_str="60 S")
    row = replace(row, history=replace(row.history, request_spec=short_request))
    assert _dispatch(StrategyRunner(), row, quote, now) == []
