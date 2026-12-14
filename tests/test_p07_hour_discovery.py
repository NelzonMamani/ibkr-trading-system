from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.power_hour.strategy import PowerHourDiscoveryCandidate
from test_p07_late_levels import _case
from test_opening_drive_strategy_modes import measured_opening
from test_power_hour_replay import _run


@pytest.mark.parametrize("side", ["LONG","SHORT"])
@pytest.mark.parametrize("early", [True, False])
def test_unlabelled_discovery_observes_exchange_close(measured_opening, monkeypatch, side, early):
    row, quote, now = _case(measured_opening, monkeypatch, "LATE_SESSION_EXTREME_BREAK", side, early=early)
    row = PowerHourDiscoveryCandidate(row.candidate, row.history, row.target_r, row.maximum_hold, row.baseline_bars)
    runner = StrategyRunner()
    intent, = _run(runner, row, quote, now)
    assert intent.direction == side
    assert "LATE_SESSION_EXTREME_BREAK" in intent.setup_metadata["qualifying_choices"]
    assert _run(runner, row, quote, now) == []
    assert _run(StrategyRunner(), row, quote, now, mode=RunMode.PAPER) == []
    assert _run(StrategyRunner(), row, quote, now, mode=RunMode.LIVE) == []
    assert _run(StrategyRunner(), row, quote, now-timedelta(hours=1)) == []
    impossible = replace(row.history.request_spec, duration_str="60 S")
    assert _run(StrategyRunner(), replace(row,history=replace(row.history,request_spec=impossible)),quote,now) == []
