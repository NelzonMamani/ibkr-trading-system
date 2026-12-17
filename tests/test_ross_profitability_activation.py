from __future__ import annotations

import pytest

from src.config.config_resolver import set_config_overrides
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
)
from src.strategies.ross_momentum.patterns.pattern_evaluator import PatternEvaluationSummary
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.ross_momentum.strategy import RossMomentumStrategy
from src.strategies.strategy_contracts import (
    DecisionType,
    MarketContext,
    ScannerContext,
    SessionContext,
    StrategyInput,
)

@pytest.fixture(autouse=True)
def _sim_mode_for_intent_unit_tests():
    set_config_overrides({"RUN_MODE": "SIM", "RUN_MODE_EFFECTIVE": "SIM"})
    yield
    set_config_overrides({})

def _inputs(
    symbol: str = "ROSSX",
    session: str = "PRE",
    spread: float = 0.02,
    rvol: float = 3.0,
    price: float = 11.5,
) -> StrategyInput:
    return StrategyInput(
        symbol=symbol,
        session_context=SessionContext.PRE,
        scanner_context=ScannerContext(score=0.9, rank=1),
        market_context=MarketContext(
            price=price,
            spread=spread,
            volume=250000,
            rvol=rvol,
            session_label=session,
            key_levels={
                "PREMARKET_HIGH": 11.2,
                "PREMARKET_LOW": 10.8,
                "HOD": 11.4,
                "PULLBACK_HIGH": 11.0,
                "PULLBACK_LOW": 10.9,
                "MICRO_PULLBACK_HIGH": 11.1,
                "MICRO_PULLBACK_LOW": 10.95,
            },
        ),
        news_context={"gap_pct": 9.0, "session_phase": session},
        pattern_inputs=[
            PatternInputs(
                symbol=symbol,
                timeframe="1m",
                candles=[
                    Candle(open=10.0, high=10.6, low=9.9, close=10.5, volume=1000),
                    Candle(open=10.5, high=11.0, low=10.4, close=10.9, volume=1400),
                ],
                session_context=SessionContext.PRE,
                levels=LevelSet(premarket_high=11.2, hod=11.4, prior_close=9.8),
                indicators=IndicatorSet(ema9=10.7, ema20=10.4, vwap=10.6),
                liquidity_context=LiquidityContext(spread=spread, float_millions=10.0, rvol=rvol),
            )
        ],
    )


def _summary(pattern_name: str, detected: bool = True, confidence: float = 0.8) -> PatternEvaluationSummary:
    result = PatternResult(
        setup_id=pattern_name,
        pattern_name=pattern_name,
        pattern_family=PatternFamily.BREAKOUT,
        detected=detected,
        direction=Direction.LONG,
        confidence=confidence,
        setup_quality_tags=["K_VOLUME_CONFIRM"],
        stop_suggestion="below structure",
        rejection_reason=None if detected else "not_detected",
    )
    return PatternEvaluationSummary(
        all_results=[result],
        best_long_setup=result if detected else None,
        best_short_setup=None,
        conflict_flag=False,
        combined_rationale_text="test",
        veto_flags=[],
    )


def test_case_a_premarket_high_break_emits_intent(capsys) -> None:
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("PREMARKET_HIGH_BREAK")  # type: ignore[assignment]
    decision = strategy.evaluate("ROSSA", _inputs("ROSSA", "PRE"))
    out = capsys.readouterr().out
    assert decision.decision_type == DecisionType.EMIT_INTENT
    assert decision.intents
    assert "[ROSS][PATTERN][START]" in out
    assert "[ROSS][TRIGGER][RESULT]" in out
    assert "[ROSS][INTENT][CREATED]" in out


def test_case_b_first_pullback_emits_intent() -> None:
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("FIRST_PULLBACK")  # type: ignore[assignment]
    decision = strategy.evaluate("ROSSB", _inputs("ROSSB", "RTH_OPEN"))
    assert decision.decision_type == DecisionType.EMIT_INTENT
    assert decision.intents


def test_case_c_micro_pullback_emits_intent() -> None:
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("MICRO_PULLBACK")  # type: ignore[assignment]
    decision = strategy.evaluate("ROSSC", _inputs("ROSSC", "RTH_OPEN"))
    assert decision.decision_type == DecisionType.EMIT_INTENT
    assert decision.intents


def test_case_d_pattern_valid_but_trigger_not_fired_logs_no_signal(capsys) -> None:
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("FIRST_PULLBACK")  # type: ignore[assignment]
    bad_inputs = _inputs("ROSSD", "PRE", rvol=3.0, price=10.95)
    bad_inputs.market_context.key_levels.pop("PULLBACK_LOW")
    bad_inputs.market_context.key_levels.pop("MICRO_PULLBACK_LOW")
    bad_inputs.market_context.key_levels["PULLBACK_HIGH"] = 12.0
    decision = strategy.evaluate("ROSSD", bad_inputs)
    out = capsys.readouterr().out
    assert decision.decision_type in {DecisionType.WATCH, DecisionType.NO_ACTION}
    assert "[ROSS][TRIGGER][REJECT]" in out
    assert "[ROSS][END_TO_END][NO_SIGNAL]" in out


def test_case_e_trigger_fires_and_risk_layer_can_block(capsys) -> None:
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("HOD_BREAK")  # type: ignore[assignment]
    blocked_inputs = _inputs("ROSSE", "RTH_MID", spread=0.5)
    decision = strategy.evaluate("ROSSE", blocked_inputs)
    out = capsys.readouterr().out
    assert decision.intents == []
    assert (
        "[ROSS][CONFIRM][BLOCK]" in out
        or "BLOCKED_AT_PATTERN" in out
    )
    assert (
        "BLOCKED_AT_CONFIRMATION" in out
        or "BLOCKED_AT_PATTERN" in out
    )


@pytest.mark.parametrize("field,value,reason", [
    ("spread", None, "SPREAD_INVALID"),
    ("spread", "unknown", "SPREAD_INVALID"),
    ("spread", False, "SPREAD_INVALID"),
    ("spread", -0.01, "SPREAD_INVALID"),
    ("spread", float("-inf"), "SPREAD_INVALID"),
    ("spread", float("nan"), "SPREAD_INVALID"),
    ("spread", 10 ** 400, "SPREAD_INVALID"),
    ("price", None, "PRICE_INVALID"),
    ("price", False, "PRICE_INVALID"),
    ("price", -1, "PRICE_INVALID"),
    ("price", float("nan"), "PRICE_INVALID"),
    ("price", float("inf"), "PRICE_INVALID"),
    ("price", 10 ** 400, "PRICE_INVALID"),
    ("rvol", None, "RVOL_INVALID"),
    ("rvol", False, "RVOL_INVALID"),
    ("rvol", -1, "RVOL_INVALID"),
    ("rvol", float("nan"), "RVOL_INVALID"),
    ("rvol", float("inf"), "RVOL_INVALID"),
    ("rvol", 10 ** 400, "RVOL_INVALID"),
    ("volume", None, "VOLUME_INVALID"),
    ("volume", -1, "VOLUME_INVALID"),
    ("volume", float("nan"), "VOLUME_INVALID"),
    ("volume", float("inf"), "VOLUME_INVALID"),
    ("volume", 10 ** 400, "VOLUME_INVALID"),
    ("volume", True, "VOLUME_INVALID"),
])
def test_fast_override_cannot_bypass_invalid_market_evidence(field, value, reason, capsys):
    from dataclasses import replace

    inputs = _inputs("ROSSX", "RTH_OPEN")
    inputs = replace(inputs, market_context=replace(inputs.market_context, **{field: value}),
                     news_context={"pct_change": 15, "session_phase": "RTH_OPEN"})
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("FIRST_PULLBACK")
    decision = strategy.evaluate("ROSSX", inputs)
    assert not decision.intents
    assert decision.decision_type != DecisionType.EMIT_INTENT
    assert reason in capsys.readouterr().out


@pytest.mark.parametrize("spread", [0.0, 0.06])
def test_valid_spread_at_confirmation_boundaries_remains_eligible(spread):
    strategy = RossMomentumStrategy()
    strategy._evaluator.evaluate = lambda *_: _summary("FIRST_PULLBACK")
    decision = strategy.evaluate("ROSSX", _inputs(spread=spread))
    assert decision.decision_type == DecisionType.EMIT_INTENT


@pytest.mark.parametrize("bad_level", [False, 0, -1, "unknown", float("nan"), 10 ** 400])
def test_invalid_supplied_hod_cannot_fall_back_to_pattern_hod(bad_level):
    from dataclasses import replace
    from src.strategies.ross_momentum.strategy import _first_valid_fast_trigger

    inputs = _inputs("ROSSX", "RTH_OPEN")
    pattern = replace(
        inputs.pattern_inputs[0],
        levels=LevelSet(hod=11.4, premarket_high=None, prior_close=9.8),
    )
    inputs = replace(
        inputs,
        market_context=replace(
            inputs.market_context,
            key_levels={"HOD": bad_level, "PREMARKET_HIGH": None, "PULLBACK_HIGH": None},
        ),
        news_context={"pct_change": 15, "session_phase": "RTH_OPEN"},
        pattern_inputs=[pattern],
    )

    assert _first_valid_fast_trigger("ROSSX", inputs) is None


@pytest.mark.parametrize("bad", [True, False, "unknown", float("nan"), float("inf"), 10 ** 400])
@pytest.mark.parametrize("primary", [True, False])
def test_bad_gain_cannot_authorize_fast_entry(bad, primary):
    from dataclasses import replace
    from src.strategies.ross_momentum.strategy import _first_valid_fast_trigger

    news = {"pct_change": bad, "gap_pct": 15} if primary else {"gap_pct": bad}
    inputs = replace(_inputs(), news_context=news)
    assert _first_valid_fast_trigger("ROSSX", inputs) is None


@pytest.mark.parametrize("news,override", [
    ({}, False), ({"gap_pct": 15}, True), ({"pct_change": None, "gap_pct": 15}, True),
    ({"pct_change": 9, "gap_pct": 15}, False), ({"pct_change": 10}, True),
])
def test_fast_entry_retains_valid_gain_precedence(news, override):
    from dataclasses import replace
    from src.strategies.ross_momentum.strategy import _first_valid_fast_trigger

    result = _first_valid_fast_trigger("ROSSX", replace(_inputs(), news_context=news))
    assert result is not None
    assert ("OVERRIDE" in result.setup_id) is override
