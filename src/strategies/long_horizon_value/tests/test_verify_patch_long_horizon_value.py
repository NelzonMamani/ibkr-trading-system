import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_value.runner import LongHorizonValueRunner
from src.strategies.long_horizon_value.strategy import LongHorizonValueStrategy
from src.strategies.long_horizon_value.strategy_policy import (
    MAX_SINGLE_POSITION_PCT,
    MIN_OPERATING_YEARS,
    portfolio_allows,
    required_margin_of_safety,
)


def test_long_horizon_policy_loads_with_invariants() -> None:
    assert MIN_OPERATING_YEARS >= 5
    assert 0.0 < MAX_SINGLE_POSITION_PCT <= 0.2
    assert required_margin_of_safety("LOW") > required_margin_of_safety("HIGH")
    assert portfolio_allows(MAX_SINGLE_POSITION_PCT)


@pytest.mark.parametrize("mode", [RunMode.SIM, RunMode.PAPER])
def test_registered_long_horizon_fallback_stays_diagnostic(mode, capsys) -> None:
    set_config_overrides({
        "SELECTED_STRATEGY": "long_horizon_value",
        "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "LONG_HORIZON_VALUE_STRATEGY_ENABLED": True,
        "RUN_MODE": mode.value,
        "SCANNER_DATA_SOURCE": "IBKR",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert isinstance(runner.strategies[0], LongHorizonValueStrategy)
        result = runner.process(
            strategy_key="long_horizon_value",
            watchlist=[{"symbol": "AAPL"}],
            snapshots={},
            session_label="RTH",
            timestamp_utc="2026-11-13T16:30:00+00:00",
            mode=mode,
            session_phase="RTH_MID",
        )
    finally:
        set_config_overrides(None)

    assert result == []
    assert "diagnostic_candidates=1" in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.SIM, RunMode.PAPER, "SIM", "PAPER"])
def test_long_horizon_runner_keeps_one_deterministic_preview_even_with_approval(mode) -> None:
    runner = LongHorizonValueRunner()
    context = {
        "watchlist": [{"symbol": "AAPL"}, {"symbol": "MSFT"}],
        "mode": mode,
        "session_label": "CLOSED",
        "manual_approval": True,
    }
    result = runner.run(context)
    assert result == runner.run(context)
    assert result["trade_intents"] == []
    previews = [r for r in result["reports"] if r["status"] == "FALLBACK_DIAGNOSTIC"]
    assert len(previews) == 1
    assert previews[0]["symbol"] == "AAPL" and previews[0]["direction"] == "LONG"
    assert previews[0]["synthetic"] is True and previews[0]["executable"] is False
    assert any(r["status"] == "CAPITAL_ALLOCATION_SNAPSHOT" for r in result["reports"])
    assert any(r["status"] == "VALUATION_DATA_MISSING" for r in result["reports"])
    assert result["reports"][-1]["mode"] == getattr(mode, "value", mode)


def test_long_horizon_fallback_disabled_in_live_and_read_only() -> None:
    strategy = LongHorizonValueStrategy()
    kwargs = dict(
        watchlist=[{"symbol": "AAPL"}],
        snapshots={},
        session_label="REG",
        timestamp_utc="2026-02-14T14:55:00+00:00",
        session_phase="MORNING",
    )

    assert strategy.process_watchlist(mode=RunMode.LIVE, **kwargs) == []
    assert strategy.process_watchlist(mode=RunMode.READ_ONLY, **kwargs) == []


@pytest.mark.parametrize("mode", [RunMode.LIVE, RunMode.READ_ONLY, "LIVE", "READ_ONLY", "INVALID", None])
def test_long_horizon_runner_does_not_infer_a_sim_preview_from_other_or_unknown_mode(mode) -> None:
    result = LongHorizonValueRunner().run({"watchlist": [{"symbol": "AAPL"}], "mode": mode})
    assert result["trade_intents"] == []
    statuses = {report["status"] for report in result["reports"]}
    assert "FALLBACK_DISABLED" in statuses
    assert "NO_SYMBOLS" not in statuses
    assert "FALLBACK_DIAGNOSTIC" not in statuses


def test_long_horizon_does_not_claim_underwriting_when_source_owner_is_unavailable() -> None:
    result = LongHorizonValueRunner().run(
        {"watchlist": [{"symbol": "AAPL"}], "mode": RunMode.SIM, "session_label": "CLOSED"}
    )
    statuses = {report["status"] for report in result["reports"]}
    assert "UNDERWRITING_UNAVAILABLE" in statuses
    assert "UNDERWRITING_BATCH_EXECUTED" not in statuses


def test_long_horizon_underwriting_batch_is_skipped_during_rth() -> None:
    runner = LongHorizonValueRunner()

    def _should_not_run(**kwargs):
        raise AssertionError(f"underwriting batch should be skipped during RTH: {kwargs}")

    runner._run_underwriting_batch = _should_not_run  # type: ignore[method-assign]
    result = runner.run(
        {
            "watchlist": [{"symbol": "AAPL"}],
            "mode": RunMode.SIM.value,
            "session_label": "RTH",
        }
    )
    statuses = [report.get("status") for report in result.get("reports", [])]
    assert "UNDERWRITING_SKIPPED_SESSION_GUARD" in statuses
