from src.config.runtime_config import RunMode
from src.strategies.volatility_expansion.strategy import VolatilityExpansionStrategy


def _watchlist(symbol: str = "AAPL") -> list[dict]:
    return [{"symbol": symbol}]


def test_strategy_labels_deterministic_simulation_and_blocks_paper() -> None:
    strategy = VolatilityExpansionStrategy()
    kwargs = dict(
        watchlist=_watchlist("NVDA"),
        snapshots={},
        session_label="RTH",
        timestamp_utc="2026-11-13T19:38:00+00:00",
        session_phase="LATE",
    )
    sim = strategy.process_watchlist(mode=RunMode.SIM, **kwargs)
    paper = strategy.process_watchlist(mode=RunMode.PAPER, **kwargs)
    assert len(sim) == 1 and not paper
    assert sim[0].synthetic
    assert sim[0].strategy_name == strategy.name
    assert sim == strategy.process_watchlist(mode=RunMode.SIM, **kwargs)


def test_strategy_returns_empty_in_read_only_and_live() -> None:
    strategy = VolatilityExpansionStrategy()
    kwargs = dict(
        watchlist=_watchlist(),
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T19:30:00+00:00",
        session_phase="MORNING",
    )
    assert strategy.process_watchlist(mode=RunMode.READ_ONLY, **kwargs) == []
    assert strategy.process_watchlist(mode=RunMode.LIVE, **kwargs) == []


def test_strategy_handles_empty_watchlist() -> None:
    strategy = VolatilityExpansionStrategy()
    intents = strategy.process_watchlist(
        watchlist=[],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T19:30:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
