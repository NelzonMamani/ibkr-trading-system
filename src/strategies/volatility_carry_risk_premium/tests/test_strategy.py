import pytest

from src.config.runtime_config import RunMode
from src.strategies.volatility_carry_risk_premium.strategy import VolatilityCarryRiskPremiumStrategy


def _entry(**overrides):
    base = {"symbol": "AAPL"}
    base.update({'iv_rank': 0.8, 'realized_vol': 0.2, 'implied_vol': 0.3})
    base.update(overrides)
    return base


def test_strategy_blocks_single_leg_in_sim() -> None:
    strategy = VolatilityCarryRiskPremiumStrategy()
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
    strategy = VolatilityCarryRiskPremiumStrategy()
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
    strategy = VolatilityCarryRiskPremiumStrategy()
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
    strategy = VolatilityCarryRiskPremiumStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry()],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T15:00:00+00:00",
        mode=RunMode.SIM,
        session_phase="MORNING",
    )
    assert intents == []
    assert "symbol=AAPL reason=VOLATILITY_INSTRUMENT_UNQUALIFIED" in capsys.readouterr().out


@pytest.mark.parametrize("invalid", [1.01, "80"])
def test_invalid_normalized_iv_rank_does_not_hide_the_next_measurement(capsys, invalid):
    strategy = VolatilityCarryRiskPremiumStrategy()
    intents = strategy.process_watchlist(
        watchlist=[_entry(symbol="INVALID", iv_rank=invalid), _entry(iv_rank=1.0)],
        snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T14:50:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert intents == []
    assert capsys.readouterr().out.splitlines() == [
        "[VOLATILITY_CARRY][BLOCK] symbol=AAPL reason=VOLATILITY_INSTRUMENT_UNQUALIFIED",
    ]
