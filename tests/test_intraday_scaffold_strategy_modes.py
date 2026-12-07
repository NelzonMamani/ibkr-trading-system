"""Intraday proxies stay in the synthetic Runner lane."""

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner


@pytest.mark.parametrize(
    ("strategy_key", "strategy_name"),
    [
        ("vwap_reclaim", "VwapReclaimStrategy"),
        ("power_hour", "PowerHourStrategy"),
        ("volatility_expansion", "VolatilityExpansionStrategy"),
        ("range_bound_fade", "RangeBoundFadeStrategy"),
        ("support_resistance_channel", "SupportResistanceChannelStrategy"),
    ],
)
@pytest.mark.parametrize("mode", tuple(RunMode))
def test_registered_intraday_proxy_is_synthetic_in_sim_only(strategy_key, strategy_name, mode):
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
            watchlist=[{"symbol": "NVDA"}],
            snapshots={},
            session_label="RTH",
            timestamp_utc="2026-11-13T19:38:00+00:00",
            mode=mode,
            session_phase="LATE",
        )
        if mode == RunMode.SIM:
            assert len(intents) == 1
            assert intents[0].synthetic
            assert intents[0].strategy_name == strategy_name
        else:
            assert intents == []
    finally:
        set_config_overrides(None)
