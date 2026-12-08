from src.config.runtime_config import RunMode
from src.strategies.regime_adaptive_meta_allocator.strategy import (
    RegimeAdaptiveMetaAllocatorStrategy,
)


def test_simulation_has_no_allocation_from_a_symbol_watchlist(capsys) -> None:
    strategy = RegimeAdaptiveMetaAllocatorStrategy()
    intents = strategy.process_watchlist(
        watchlist=[{"symbol": "AAPL"}],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
    assert "reason=VALIDATED_STRATEGY_ALLOCATIONS_UNAVAILABLE" in capsys.readouterr().out
