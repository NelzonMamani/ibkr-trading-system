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


@pytest.mark.parametrize(("strategy_key", "time", "phase", "facts"), [
    ("opening_drive", "2026-11-13T14:38:00+00:00", "MORNING", {}),
    ("vwap_reclaim", "2026-11-13T19:38:00+00:00", "LATE", {}),
    ("power_hour", "2026-11-13T19:38:00+00:00", "LATE", {}),
    ("volatility_expansion", "2026-11-13T19:38:00+00:00", "LATE", {}),
    ("range_bound_fade", "2026-11-13T19:38:00+00:00", "LATE", {}),
    ("support_resistance_channel", "2026-11-13T19:38:00+00:00", "LATE", {}),
    ("volatility_contraction_breakout", "2026-11-13T19:38:00+00:00", "LATE", {
        "contraction_pct": 1.5, "breakout_volume_ratio": 1.8, "breakout_triggered": True,
    }),
])
@pytest.mark.parametrize("symbol", [123, True, ["NVDA"], " "])
def test_sim_proxy_skips_a_malformed_symbol_and_keeps_the_next_row(strategy_key, time, phase, facts, symbol):
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key, "RUN_MODE": "SIM", "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        intents = StrategyRunner().process(
            strategy_key=strategy_key, watchlist=[{"symbol": symbol, **facts}, {"symbol": "NVDA", **facts}],
            snapshots={}, session_label="RTH", timestamp_utc=time, mode=RunMode.SIM, session_phase=phase,
        )
        assert [intent.symbol for intent in intents] == ["NVDA"]
        assert intents[0].synthetic
    finally:
        set_config_overrides(None)


def test_opening_proxy_retains_watchlist_order_and_existing_symbol_spelling():
    set_config_overrides({
        "SELECTED_STRATEGY": "opening_drive", "RUN_MODE": "SIM", "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        intents = StrategyRunner().process(
            strategy_key="opening_drive", watchlist=[{"symbol": "nvda"}, {"symbol": "AAPL"}],
            snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T14:38:00+00:00",
            mode=RunMode.SIM, session_phase="MORNING",
        )
        assert [intent.symbol for intent in intents] == ["nvda"]
    finally:
        set_config_overrides(None)
