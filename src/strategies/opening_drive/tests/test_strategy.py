import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.opening_drive.strategy import OpeningDriveStrategy


@pytest.mark.parametrize("mode", tuple(RunMode))
def test_runner_distinguishes_the_opening_drive_simulation(mode: RunMode) -> None:
    set_config_overrides({
        "SELECTED_STRATEGY": "opening_drive",
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert len(runner.strategies) == 1
        assert isinstance(runner.strategies[0], OpeningDriveStrategy)

        def process():
            return runner.process(
                strategy_key="opening_drive",
                watchlist=[{"symbol": "TEST"}],
                snapshots={},
                session_label="RTH",
                timestamp_utc="2026-11-13T14:38:00+00:00",
                mode=mode,
                session_phase="MORNING",
            )

        intents = process()
        if mode == RunMode.SIM:
            assert len(intents) == 1
            assert intents[0].synthetic
            assert intents[0].strategy_name == "OpeningDriveStrategy"
            assert intents == process()
        else:
            assert intents == []
    finally:
        set_config_overrides(None)


def test_strategy_handles_empty_watchlist() -> None:
    strategy = OpeningDriveStrategy()
    intents = strategy.process_watchlist(
        watchlist=[],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T19:30:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
