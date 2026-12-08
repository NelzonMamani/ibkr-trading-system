import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.time_based_seasonality.strategy import TimeBasedSeasonalityStrategy


@pytest.mark.parametrize(("timestamp", "expected"), [
    ("2026-02-14T01:00:00Z", 1),
    ("2026-02-13T20:00:00-05:00", 1),
    ("2026-02-14T02:00:00+01:00", 1),
    ("2026-02-14T01:00:00+01:00", 0),
    ("2026-02-14T01:00:00", 0),
    ("2026-02-14", 0),
    ("0001-01-01T01:00:00+02:00", 0),
    ("invalid-timestamp", 0),
])
def test_selected_seasonality_scaffold_uses_the_utc_instant(timestamp, expected):
    strategy_key = "time_based_seasonality"
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key,
        "RUN_MODE": "SIM",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        intents = StrategyRunner().process(
            strategy_key=strategy_key, watchlist=[{"symbol": "AAPL"}], snapshots={},
            session_label="REG", timestamp_utc=timestamp, mode=RunMode.SIM, session_phase="MORNING",
        )
        assert len(intents) == expected
    finally:
        set_config_overrides(None)


def test_bucket_window_emits_synthetic_simulation() -> None:
    strategy = TimeBasedSeasonalityStrategy()
    intents = strategy.process_watchlist(
        watchlist=[{"symbol": "AAPL"}],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T01:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert len(intents) == 1 and intents[0].synthetic


def test_outside_bucket_no_trade() -> None:
    strategy = TimeBasedSeasonalityStrategy()
    intents = strategy.process_watchlist(
        watchlist=[{"symbol": "AAPL"}],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T03:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
