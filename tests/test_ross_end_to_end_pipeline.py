from src.config.config_resolver import set_config_overrides
from src.core.stop_controller import StopController
from src.execution.execution_engine import ExecutionEngine
from src.risk.risk_engine import RiskEngine
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
)
from src.strategies.ross_momentum.strategy import RossMomentumStrategy
from src.strategies.strategy_contracts import (
    DecisionType,
    MarketContext,
    ScannerContext,
    SessionContext,
    StrategyInput,
)


def _ross_inputs(symbol: str = "ROSSX") -> StrategyInput:
    candles = [
        Candle(open=10.0, high=10.4, low=9.9, close=10.3, volume=1000),
        Candle(open=10.3, high=10.7, low=10.2, close=10.6, volume=1300),
        Candle(open=10.6, high=11.0, low=10.5, close=10.7, volume=1800),
        Candle(open=10.75, high=11.35, low=10.65, close=11.28, volume=2600),
    ]
    pattern_inputs = PatternInputs(
        symbol=symbol,
        timeframe="1m",
        candles=candles,
        session_context=SessionContext.PRE,
        levels=LevelSet(premarket_high=10.8, hod=11.2, prior_close=9.8),
        indicators=IndicatorSet(ema9=10.7, ema20=10.4, vwap=10.6),
        liquidity_context=LiquidityContext(spread=0.02, float_millions=10.0, rvol=3.0),
        news_context={"catalyst": "news"},
    )
    return StrategyInput(
        symbol=symbol,
        session_context=SessionContext.PRE,
        scanner_context=ScannerContext(score=0.9, rank=1),
        market_context=MarketContext(
            price=11.28,
            spread=0.02,
            volume=300000,
            rvol=3.0,
            session_label="PRE",
        ),
        news_context={"gap_pct": 8.0, "session_phase": "RTH_OPEN"},
        pattern_inputs=[pattern_inputs],
    )


def test_ross_pipeline_emits_intent_passes_risk_and_reaches_execution() -> None:
    set_config_overrides(
        {"RUN_MODE": "PAPER", "EXECUTION_ENABLED": True, "ACTIVE_SESSIONS": ["PRE", "RTH"]}
    )
    try:
        strategy = RossMomentumStrategy()
        decision = strategy.evaluate("ROSSX", _ross_inputs())

        assert decision.decision_type == DecisionType.EMIT_INTENT
        assert decision.intents

        stop_controller = StopController()
        risk_engine = RiskEngine(stop_controller=stop_controller)
        risk_decision = risk_engine.evaluate_strategy_payload(strategy.to_risk_payload(decision))
        risk_decision.decision_id = "ross-e2e-paper"

        assert risk_decision.allowed is True
        assert risk_decision.overall_action == "ALLOW"

        execution_engine = ExecutionEngine(stop_controller=stop_controller)
        execution_engine.current_tick = 1
        execution_result = execution_engine.execute_trade(risk_decision)

        assert execution_result.status in {
            "SIMULATED",
            "PARTIAL",
            "FULL",
            "NOT_FILLED",
            "REJECTED",
            "EXPIRED",
        }
    finally:
        set_config_overrides(None)


def test_ross_pipeline_read_only_is_explicitly_blocked() -> None:
    set_config_overrides(
        {
            "RUN_MODE": "READ_ONLY",
            "EXECUTION_ENABLED": True,
            "ACTIVE_SESSIONS": ["PRE", "RTH"],
        }
    )
    try:
        strategy = RossMomentumStrategy()
        decision = strategy.evaluate("ROSSX", _ross_inputs())
        assert decision.decision_type == DecisionType.BLOCK
        assert decision.risk_flags == ["READ_ONLY_MODE"]
        assert decision.intents == []

    finally:
        set_config_overrides(None)


def test_selected_pre_breakout_emits_symbol_bound_intent_in_sim():
    """Exercise the actual gates and strategy together with synthetic market inputs."""
    from dataclasses import replace
    from test_ross_pr3_watchlist_focus_proof import _focus_context, _thresholds_for
    from src.scanner.scanner_runner import _candidate_from_context, _evaluate_gates, _evaluate_focus_gates
    from src.strategies.ross_momentum.strategy_policy import select_watchlist

    try:
        thresholds = _thresholds_for("PRE", mode="SIM")
        set_config_overrides({"RUN_MODE": "SIM", "EXECUTION_ENABLED": False, "ACTIVE_SESSIONS": ["PRE", "RTH"]})
        row = _focus_context(
            session="PRE", symbol="BRKX", last_price=11.28, bid=11.27, ask=11.29,
            pct_change=15.1, prev_close=9.8, dollar_volume=11280000,
            float_shares=10000000, catalyst_status="CONFIRMED",
        )
        news = dict(news_present=True, catalyst_type="CONTRACT", news_count=1, ross_catalyst_valid=True)
        assert _evaluate_gates(row, thresholds) is None
        candidate = _candidate_from_context(
            row, news, thresholds, drop_reason=None, timestamp_utc="2026-06-12T12:45:00+00:00",
        )
        selected, = select_watchlist([candidate])
        assert _evaluate_focus_gates(row, thresholds) is None
        base = _ross_inputs(selected.symbol)
        pattern, = base.pattern_inputs
        liquidity = replace(pattern.liquidity_context, rvol=selected.rvol)
        inputs = replace(
            base, pattern_inputs=[replace(pattern, liquidity_context=liquidity)],
            market_context=replace(base.market_context, price=selected.last_price,
                                   volume=selected.volume, rvol=selected.rvol),
            news_context={**news, "gap_pct": selected.pct_change, "session_phase": "PREMARKET"},
        )
        strategy = RossMomentumStrategy()
        decision = strategy.evaluate(selected.symbol, inputs)
        assert decision.decision_type == DecisionType.EMIT_INTENT
        intent, = decision.intents
        assert intent.symbol == row["symbol"]
        assert "trigger_name=HOD_BREAK_FAST" in intent.rationale_text
        assert intent.invalidations
        risk = RiskEngine(stop_controller=StopController()).evaluate_strategy_payload(
            strategy.to_risk_payload(decision)
        )
        assert risk.symbol == selected.symbol
        assert not risk.allowed
        assert "EXECUTION_DISABLED" in risk.risk_reasons
    finally:
        set_config_overrides(None)
