from src.config.runtime_config import RunMode
from src.strategies.opening_drive.strategy import OpeningDriveStrategy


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
