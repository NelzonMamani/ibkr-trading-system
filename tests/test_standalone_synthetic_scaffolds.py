"""Selected strategy runner keeps market-independent fixtures out of broker modes."""

from types import SimpleNamespace

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner


@pytest.mark.parametrize(
    ("key", "strategy_name"),
    [
        ("cross_sectional_relative_strength_rotation", "CrossSectionalRelativeStrengthRotationStrategy"),
        ("time_based_seasonality", "TimeBasedSeasonalityStrategy"),
        ("trend_following_classic", "TrendFollowingClassicStrategy"),
        ("long_horizon_quality_compounder", "LongHorizonQualityCompounderStrategy"),
    ],
)
@pytest.mark.parametrize("mode", tuple(RunMode))
def test_selected_synthetic_strategy_dispatch_is_sim_only(key, strategy_name, mode):
    set_config_overrides({
        "SELECTED_STRATEGY": key,
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert [strategy.name for strategy in runner.strategies] == [strategy_name]
        intents = runner.process(
            strategy_key=key,
            watchlist=[{"symbol": symbol} for symbol in ("AAPL", "F", "IBM", "MSFT")],
            snapshots={},
            session_label="REG",
            timestamp_utc="2026-02-14T01:00:00+00:00",
            mode=mode,
            session_phase="MORNING",
        )
        if mode == RunMode.SIM:
            assert intents and all(intent.synthetic for intent in intents)
            assert {intent.strategy_name for intent in intents} == {strategy_name}
        else:
            assert intents == []
    finally:
        set_config_overrides(None)


@pytest.mark.parametrize("key", [
    "cross_sectional_relative_strength_rotation",
    "time_based_seasonality",
    "trend_following_classic",
    "long_horizon_quality_compounder",
])
def test_research_scaffolds_only_use_nonblank_string_symbols(key):
    set_config_overrides({
        "SELECTED_STRATEGY": key, "RUN_MODE": "SIM", "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        invalid = [{"symbol": i} for i in range(1, 12)] + [
            {"symbol": "  "}, {"symbol": True}, SimpleNamespace(symbol=["AAPL"]),
        ]
        valid = [{"symbol": symbol} for symbol in ("AAPL", "F", "IBM", "MSFT")]

        def dispatch(rows):
            return runner.process(
                strategy_key=key, watchlist=rows, snapshots={}, session_label="REG",
                timestamp_utc="2026-02-14T01:00:00+00:00", mode=RunMode.SIM, session_phase="MORNING",
            )

        assert dispatch(invalid) == []
        expected = dispatch(valid)
        assert expected
        assert dispatch(invalid + valid + [SimpleNamespace(symbol=" aapl ")]) == expected
    finally:
        set_config_overrides(None)


@pytest.mark.parametrize("mode", tuple(RunMode))
def test_selected_allocator_cannot_emit_a_symbol_order(mode, capsys):
    key = "regime_adaptive_meta_allocator"
    set_config_overrides({
        "SELECTED_STRATEGY": key,
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert [strategy.name for strategy in runner.strategies] == [
            "RegimeAdaptiveMetaAllocatorStrategy",
        ]
        intents = runner.process(
            strategy_key=key,
            watchlist=[{"symbol": "TEST"}],
            snapshots={},
            session_label="REG",
            timestamp_utc="2026-02-14T01:00:00+00:00",
            mode=mode,
            session_phase="MORNING",
        )
        assert intents == []
        assert "reason=VALIDATED_STRATEGY_ALLOCATIONS_UNAVAILABLE" in capsys.readouterr().out
    finally:
        set_config_overrides(None)
