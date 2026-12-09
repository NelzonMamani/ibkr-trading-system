import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner


CONTRACTION = "volatility_contraction_breakout"
CARRY = "volatility_carry_risk_premium"
PAIRS = "pairs_divergence_reversion"

USABLE = {
    CONTRACTION: {
        "contraction_pct": 1.5,
        "breakout_volume_ratio": 1.8,
        "breakout_triggered": True,
    },
    CARRY: {"iv_rank": 0.8, "realized_vol": 0.2, "implied_vol": 0.3},
    PAIRS: {"pair_symbol": "HEDGE", "zscore": -2.2, "spread_reversion_signal": True},
}
STRATEGY_NAMES = {
    CONTRACTION: "VolatilityContractionBreakoutStrategy",
    CARRY: "VolatilityCarryRiskPremiumStrategy",
    PAIRS: "PairsDivergenceReversionStrategy",
}


def _run_selected_strategy(strategy_key, mode, watchlist):
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key,
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert [strategy.name for strategy in runner.strategies] == [STRATEGY_NAMES[strategy_key]]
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


@pytest.mark.parametrize("strategy_key,below_threshold", [
    (CONTRACTION, {"breakout_volume_ratio": 1.49}),
    (CARRY, {"iv_rank": 0.69}),
    (PAIRS, {"zscore": -1.99}),
])
@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_selected_strategy_refuses_missing_and_unqualified_signal(strategy_key, below_threshold, mode):
    candidates = [
        {"symbol": "MISSING"},
        {"symbol": "BELOW", **USABLE[strategy_key], **below_threshold},
    ]
    assert _run_selected_strategy(strategy_key, mode, candidates) == []


@pytest.mark.parametrize("strategy_key,malformed", [
    pytest.param(CONTRACTION, {"breakout_triggered": "False"}, id="false-breakout-text"),
    pytest.param(CONTRACTION, {"contraction_pct": "unmeasured"}, id="malformed-contraction"),
    pytest.param(CONTRACTION, {"contraction_pct": True}, id="boolean-contraction"),
    pytest.param(CONTRACTION, {"breakout_volume_ratio": float("inf")}, id="infinite-breakout-volume"),
    pytest.param(CARRY, {"realized_vol": None, "implied_vol": 1.3}, id="missing-realized-vol"),
    pytest.param(CARRY, {"realized_vol": 0.0, "implied_vol": 1.3}, id="zero-realized-vol"),
    pytest.param(CARRY, {"realized_vol": -0.2}, id="negative-realized-vol"),
    pytest.param(CARRY, {"implied_vol": float("inf")}, id="infinite-implied-vol"),
    pytest.param(CARRY, {"iv_rank": True}, id="boolean-iv-rank"),
    pytest.param(PAIRS, {"pair_symbol": None}, id="missing-pair"),
    pytest.param(PAIRS, {"pair_symbol": " bad "}, id="same-security-pair"),
    pytest.param(PAIRS, {"spread_reversion_signal": "False"}, id="false-reversion-text"),
    pytest.param(PAIRS, {"zscore": float("-inf")}, id="infinite-zscore"),
    pytest.param(PAIRS, {"zscore": 10**1000}, id="unrepresentable-zscore"),
])
def test_malformed_candidate_neither_emits_nor_aborts_next_candidate(strategy_key, malformed, capsys):
    invalid = {"symbol": "BAD", **USABLE[strategy_key], **malformed}
    valid = {"symbol": "NEXT", **USABLE[strategy_key]}
    mode = RunMode.SIM if strategy_key == CONTRACTION else RunMode.PAPER
    intents = _run_selected_strategy(strategy_key, mode, [invalid, valid])
    if strategy_key == CONTRACTION:
        assert [intent.symbol for intent in intents] == ["NEXT"]
    else:
        assert intents == []
        out = capsys.readouterr().out
        assert "[BLOCK] symbol=NEXT reason=" in out
        assert "[BLOCK] symbol=BAD reason=" not in out


@pytest.mark.parametrize("strategy_key,reason", [
    (CARRY, "VOLATILITY_INSTRUMENT_UNQUALIFIED"),
    (PAIRS, "COORDINATED_PAIR_LIFECYCLE_UNAVAILABLE"),
])
@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_qualified_measurements_do_not_create_an_unsupported_single_leg(
    strategy_key, reason, mode, capsys,
):
    candidates = [{"symbol": "QUALIFIED", **USABLE[strategy_key]}]
    assert _run_selected_strategy(strategy_key, mode, candidates) == []
    assert f"symbol=QUALIFIED reason={reason}" in capsys.readouterr().out


@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_contraction_scalar_measurements_only_support_a_simulation_fixture(mode, capsys):
    candidates = [{"symbol": "TEST", **USABLE[CONTRACTION]}]
    intents = _run_selected_strategy(CONTRACTION, mode, candidates)
    if mode == RunMode.SIM:
        assert [intent.symbol for intent in intents] == ["TEST"]
        assert intents[0].synthetic
    else:
        assert intents == []
        assert "reason=BREAKOUT_EVIDENCE_UNVERIFIED" in capsys.readouterr().out


@pytest.mark.parametrize("bad_symbol", [True, 123, ["QUALIFIED"], "   "])
@pytest.mark.parametrize("mode", list(RunMode), ids=lambda mode: mode.value)
def test_carry_invalid_symbol_does_not_hide_the_next_qualified_diagnostic(bad_symbol, mode, capsys):
    rows = [
        {"symbol": bad_symbol, **USABLE[CARRY]},
        {"symbol": "QUALIFIED", **USABLE[CARRY]},
    ]
    assert _run_selected_strategy(CARRY, mode, rows) == []
    blocks = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[VOLATILITY_CARRY][BLOCK]")]
    assert blocks == ["[VOLATILITY_CARRY][BLOCK] symbol=QUALIFIED reason=VOLATILITY_INSTRUMENT_UNQUALIFIED"]
