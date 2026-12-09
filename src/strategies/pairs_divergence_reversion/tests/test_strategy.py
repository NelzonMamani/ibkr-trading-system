from src.config.runtime_config import RunMode
from src.strategies.pairs_divergence_reversion.strategy import PairsDivergenceReversionStrategy


def _entry(**overrides):
    base = {"symbol": "AAPL"}
    base.update({'pair_symbol': 'MSFT', 'zscore': -2.2, 'spread_reversion_signal': True})
    base.update(overrides)
    return base


def test_strategy_blocks_single_leg_in_sim() -> None:
    strategy = PairsDivergenceReversionStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry()],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []


def test_strategy_blocks_single_leg_in_paper() -> None:
    strategy = PairsDivergenceReversionStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry()],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.PAPER,
        session_phase="MORNING",
    )
    assert intents == []


def test_strategy_returns_empty_in_live() -> None:
    strategy = PairsDivergenceReversionStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry(symbol="")],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.LIVE,
        session_phase="MORNING",
    )
    assert intents == []


def test_strategy_diagnoses_qualified_dict_watchlist_rows(capsys) -> None:
    strategy = PairsDivergenceReversionStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry()],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
    assert "symbol=AAPL reason=COORDINATED_PAIR_LIFECYCLE_UNAVAILABLE" in capsys.readouterr().out
