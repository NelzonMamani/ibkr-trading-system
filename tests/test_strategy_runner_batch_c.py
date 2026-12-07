import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.strategy import EventEarningsReactionStrategy


def test_strategy_runner_batch_c_selected_strategy_loads_exactly_one() -> None:
    set_config_overrides(
        {
            "SELECTED_STRATEGY": "event_earnings_reaction",
            "ENABLED_STRATEGIES": {
                "EventEarningsReactionStrategy": False,
                "EventNewsShockContinuationStrategy": False,
                "VolatilityContractionBreakoutStrategy": False,
                "VolatilityCarryRiskPremiumStrategy": False,
                "PairsDivergenceReversionStrategy": False,
            },
        }
    )
    try:
        runner = StrategyRunner()
    finally:
        set_config_overrides({})

    assert len(runner.strategies) == 1
    assert isinstance(runner.strategies[0], EventEarningsReactionStrategy)


def test_strategy_runner_batch_c_disabled_strategies_not_loaded() -> None:
    set_config_overrides(
        {
            "SELECTED_STRATEGY": "",
            "ENABLED_STRATEGIES": {
                "GapAndGoStrategy": False,
                "MomentumContinuationStrategy": False,
                "RossMomentumStrategyV1": False,
                "StatisticalIntradayMomentum": False,
                "MeanReversionStrategy": False,
                "LongHorizonValueStrategy": False,
                "EventEarningsReactionStrategy": False,
                "EventNewsShockContinuationStrategy": False,
                "VolatilityContractionBreakoutStrategy": False,
                "VolatilityCarryRiskPremiumStrategy": False,
                "PairsDivergenceReversionStrategy": False,
            },
            "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
            "STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED": False,
            "MEAN_REVERSION_STRATEGY_ENABLED": False,
            "LONG_HORIZON_VALUE_STRATEGY_ENABLED": False,
        }
    )
    try:
        runner = StrategyRunner()
    finally:
        set_config_overrides({})

    assert runner.strategies == []


@pytest.mark.parametrize("strategy_key,strategy_name,below_threshold", [
    ("event_earnings_reaction", "EventEarningsReactionStrategy",
     {"earnings_surprise": 0.04, "gap_pct": 3., "relative_volume": 2.}),
    ("event_news_shock_continuation", "EventNewsShockContinuationStrategy",
     {"news_score": 0.6, "pct_change": 4., "relative_volume": 2.}),
], ids=["earnings", "news-shock"])
@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_selected_event_adapter_refuses_watchlist_without_qualifying_signal(
    strategy_key, strategy_name, below_threshold, mode,
):
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key,
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert [strategy.name for strategy in runner.strategies] == [strategy_name]
        intents = runner.process(
            strategy_key=strategy_key,
            watchlist=[{"symbol": "MISSING"}, {"symbol": "BELOW", **below_threshold}],
            snapshots={},
            session_label="RTH_OPEN",
            timestamp_utc="2026-11-13T14:50:00+00:00",
            mode=mode,
            session_phase="RTH_OPEN",
        )
        assert intents == []
    finally:
        set_config_overrides({})
