from types import SimpleNamespace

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
    watchlist = [{"symbol": "MISSING"}, {"symbol": "BELOW", **below_threshold}]
    assert _run_selected_event(strategy_key, strategy_name, watchlist, mode) == []


def _run_selected_event(strategy_key, strategy_name, watchlist, mode):
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key,
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert [strategy.name for strategy in runner.strategies] == [strategy_name]
        return runner.process(
            strategy_key=strategy_key,
            watchlist=watchlist,
            snapshots={},
            session_label="RTH_OPEN",
            timestamp_utc="2026-11-13T14:50:00+00:00",
            mode=mode,
            session_phase="RTH_OPEN",
        )
    finally:
        set_config_overrides({})


@pytest.mark.parametrize("strategy_key,strategy_name,signal_field,at_threshold", [
    ("event_earnings_reaction", "EventEarningsReactionStrategy", "earnings_surprise",
     {"earnings_surprise": 0.05, "gap_pct": 2.0, "relative_volume": 1.5}),
    ("event_news_shock_continuation", "EventNewsShockContinuationStrategy", "news_score",
     {"news_score": 0.7, "pct_change": 3.0, "relative_volume": 1.8}),
], ids=["earnings", "news-shock"])
@pytest.mark.parametrize("bad_measurement", [
    pytest.param(True, id="bool"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param("not measured", id="malformed-number"),
    pytest.param(10**1000, id="unrepresentable-number"),
])
def test_malformed_event_measurement_neither_emits_nor_aborts_later_valid_candidate(
    strategy_key, strategy_name, signal_field, at_threshold, bad_measurement,
):
    watchlist = [
        {"symbol": "MALFORMED", **at_threshold, signal_field: bad_measurement},
        {"symbol": "VALID", **{key: str(value) for key, value in at_threshold.items()}},
    ]
    intents = _run_selected_event(strategy_key, strategy_name, watchlist, RunMode.SIM)
    assert [intent.symbol for intent in intents] == ["VALID"]


@pytest.mark.parametrize("strategy_key,strategy_name,qualified", [
    ("event_earnings_reaction", "EventEarningsReactionStrategy", {"earnings_surprise": 0.05, "gap_pct": 2.0}),
    ("event_news_shock_continuation", "EventNewsShockContinuationStrategy", {"news_score": 0.7, "pct_change": 3.0}),
], ids=["earnings", "news-shock"])
@pytest.mark.parametrize("row_factory", [dict, SimpleNamespace], ids=["mapping", "scanner-object"])
def test_present_relative_volume_is_neither_replaced_nor_reinterpreted(
    strategy_key, strategy_name, qualified, row_factory,
):
    watchlist = [
        row_factory(symbol="BOOLEAN", **qualified, relative_volume=False, rvol=2.0),
        row_factory(symbol="ZERO", **qualified, relative_volume=0.0, rvol=2.0),
        row_factory(symbol="ALIAS", **qualified, relative_volume=None, rvol=2.0),
    ]
    intents = _run_selected_event(strategy_key, strategy_name, watchlist, RunMode.SIM)
    assert [intent.symbol for intent in intents] == ["ALIAS"]


@pytest.mark.parametrize("strategy_key,strategy_name,measurements,reason", [
    ("event_earnings_reaction", "EventEarningsReactionStrategy",
     {"earnings_surprise": 0.05, "gap_pct": 2.0}, "EARNINGS_EVENT_UNVERIFIED"),
    ("event_news_shock_continuation", "EventNewsShockContinuationStrategy",
     {"news_score": 0.7, "pct_change": 3.0}, "NEWS_EVENT_UNVERIFIED"),
], ids=["earnings", "news"])
@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_plain_event_measurements_only_support_a_simulation_fixture(
    strategy_key, strategy_name, measurements, reason, mode, capsys,
):
    watchlist = [{"symbol": "TEST", "relative_volume": 2.0, **measurements}]
    intents = _run_selected_event(strategy_key, strategy_name, watchlist, mode)
    if mode == RunMode.SIM:
        assert [intent.symbol for intent in intents] == ["TEST"]
        assert intents[0].synthetic
    else:
        assert intents == []
        assert f"reason={reason}" in capsys.readouterr().out


@pytest.mark.parametrize(("strategy_key", "strategy_name", "measurements"), [
    ("event_earnings_reaction", "EventEarningsReactionStrategy",
     {"earnings_surprise": 0.05, "gap_pct": 2.0, "relative_volume": 2.0}),
    ("event_news_shock_continuation", "EventNewsShockContinuationStrategy",
     {"news_score": 0.7, "pct_change": 3.0, "relative_volume": 2.0}),
], ids=["earnings", "news"])
@pytest.mark.parametrize("row_factory", [dict, SimpleNamespace], ids=["mapping", "scanner-object"])
@pytest.mark.parametrize("bad_symbol", [123, True, ["AAPL"], "  "], ids=["integer", "bool", "list", "blank"])
def test_event_scaffold_requires_a_canonical_string_symbol(
        strategy_key, strategy_name, measurements, row_factory, bad_symbol):
    malformed = row_factory(symbol=bad_symbol, **measurements)
    qualified = row_factory(symbol=" aapl ", **measurements)
    assert not _run_selected_event(strategy_key, strategy_name, [malformed], RunMode.SIM)
    intent, = _run_selected_event(strategy_key, strategy_name, [malformed, qualified], RunMode.SIM)
    assert intent.symbol == "AAPL" and intent.synthetic
