"""Trade intent generation policy for Ross Momentum."""

from __future__ import annotations

import argparse
import os
from math import isfinite
from dataclasses import dataclass
from typing import Any, List, Mapping
from types import SimpleNamespace

from src.market_data.session_pct_change import normalize_session_label
from src.strategies.common.watchlist_measurement import finite_measurement

from src.strategies.ross_momentum.patterns.pattern_evaluator import PatternEvaluationSummary
from src.strategies.ross_momentum.patterns.pattern_evaluator import PatternEvaluator
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
)
from src.strategies.ross_momentum.patterns.setup_fidelity import claims_gap_go, is_tradeable_entry_candidate
from src.strategies.ross_momentum.patterns.pattern_types import Direction
from src.strategies.common.candles.candle_types import Candle
from src.strategies.strategy_contracts import Direction as IntentDirection
from src.strategies.strategy_contracts import TimeInForcePolicy, TradeIntent
from src.strategies.strategy_contracts import SessionContext

from .hierarchy_policy import select_dominant_setup

ALLOWED_SESSIONS = {
    "PRE",
    "RTH_OPEN",
    "RTH_MID",
    "RTH_LATE",
}
DEFAULT_PAPER_AFTER_HOURS_ALLOWED_SETUPS = {
    "TREND_CONTINUATION_STAIR_STEP",
    "MICRO_PULLBACK",
    "FLAT_TOP_BREAKOUT",
}


@dataclass(frozen=True)
class IntentPolicyConfig:
    min_confidence: float = 0.6
    debug_force_execution: bool = False
    validation_session_override: bool | None = None


def _env_flag_enabled(name: str, default: bool = False) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return str(raw_value).strip().lower() in {"1", "true", "yes", "on"}


def _env_allowed_setup_families() -> set[str]:
    raw_value = os.getenv("PAPER_AFTER_HOURS_ALLOWED_SETUPS")
    if raw_value is None or not str(raw_value).strip():
        return set(DEFAULT_PAPER_AFTER_HOURS_ALLOWED_SETUPS)
    return {
        part.strip().upper()
        for part in str(raw_value).split(",")
        if part is not None and part.strip()
    }


def _safe_float(value: object) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def validated_confidence(value: object) -> float | None:
    """Shared Ross score domain, independent of mode and admission threshold."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
        return None
    return float(value)


def _target_model_from_setup(setup: Any) -> str | None:
    explicit_target = getattr(setup, "target_suggestion", None)
    projection = None
    if getattr(setup, "setup_family_id", None) == "ABCD":
        # A descriptive target cannot override contradictory detector facts.
        # Reproduce the native detector's float operations in the same order.
        anchors = tuple(getattr(setup, name, None) for name in
                        ("anchor_a_price", "anchor_b_price", "anchor_c_price", "ab_length"))
        raw_projection = getattr(setup, "d_projection", None)
        projection = finite_measurement(raw_projection)
        trigger = finite_measurement(getattr(setup, "trigger_level", None))
        measured = any(value is not None for value in anchors) or (
            isinstance(explicit_target, str) and explicit_target.strip() == "AB measured move projection from C")
        if measured or raw_projection is not None:
            if projection is None or trigger is None or not 0 < trigger < projection:
                return None
        if measured:
            a, b, c, length = map(finite_measurement, anchors)
            if (any(value is None or value <= 0 for value in (a, b, c, length))
                    or length != b - a or projection != c + length):
                return None
    if explicit_target is not None:
        if not isinstance(explicit_target, str):
            return None
        if explicit_target.strip():
            return explicit_target.strip()
    if projection is not None:
        return f"ABCD measured move projection {projection:.4f}"
    return None


def _risk_geometry_rejection_reason(setup: Any) -> str | None:
    trigger_candidate = getattr(setup, "trigger_level", None)
    stop_candidate = getattr(setup, "stop_level", None)
    invalidation = getattr(setup, "invalidation_level", None)
    for candidate in (trigger_candidate, stop_candidate, invalidation):
        if candidate is None:
            continue
        price = _safe_float(candidate)
        if isinstance(candidate, bool) or price is None or not isfinite(price) or price <= 0:
            return "invalid_risk_geometry"
    trigger = _safe_float(trigger_candidate)
    if stop_candidate is None:
        stop_candidate = invalidation
    stop = _safe_float(stop_candidate)
    if trigger is None or stop is None:
        return None
    direction = getattr(setup, "direction", None)
    direction_value = direction.value if hasattr(direction, "value") else str(direction or "").upper()
    if direction_value == Direction.LONG.value and stop >= trigger:
        return "invalid_risk_geometry"
    if direction_value == Direction.SHORT.value and stop <= trigger:
        return "invalid_risk_geometry"
    return None


def validate_entry_contract(setup: Any) -> tuple[bool, str]:
    """Candidate-intrinsic entry law, shared by selection and intent creation.

    Detection/context signals keep their own lifecycle. This does not authorize
    a trigger, session, fresh quote, position or risk/execution outcome.
    """
    if isinstance(setup, Mapping):
        setup = SimpleNamespace(**setup)
    entry_ok, reason = is_tradeable_entry_candidate(setup)
    if not entry_ok:
        return False, reason
    if str(getattr(setup, "setup_family_id", "")).upper() == "PREMARKET_HIGH_BREAK":
        for name in ("trigger_level", "stop_level", "invalidation_level"):
            raw = getattr(setup, name, None)
            if raw is None:
                return False, "pmh_missing_entry_authority"
            value = _safe_float(raw)
            if isinstance(raw, bool) or value is None or not isfinite(value) or value <= 0:
                return False, "pmh_invalid_entry_authority"
    if claims_gap_go(setup):
        metadata = getattr(setup, "setup_metadata", {}) or {}
        if not isinstance(metadata, Mapping):
            return False, "gap_go_invalid_contract_metadata"
        block = metadata.get("entry_contract_block_reason")
        if block:
            return False, str(block)
        # Missing GAP_GO structural authority cannot inherit generic stop levels.
        values = [_safe_float(getattr(setup, name, None)) for name in
                  ("trigger_level", "stop_level", "invalidation_level")]
        if any(value is None or not isfinite(value) or value <= 0 for value in values):
            return False, "gap_go_structural_stop_authority_missing"
        if not isinstance(getattr(setup, "trigger_type", None), str):
            return False, "gap_go_trigger_reference_mismatch"
        expected_reference = {"PMH_BREAK": "premarket_high", "HOD_BREAK": "hod",
                              "BREAK_AND_HOLD": "opening_range_high"}.get(getattr(setup, "trigger_type", None))
        if (expected_reference is None or metadata.get("trigger_reference_name") != expected_reference
                or isinstance(metadata.get("trigger_reference_level"), bool)
                or metadata.get("trigger_reference_level") != values[0]):
            return False, "gap_go_trigger_reference_mismatch"
        if values[2] >= values[0]:
            return False, "invalid_risk_geometry"
    reason = _risk_geometry_rejection_reason(setup)
    if reason is not None:
        return False, reason
    if _target_model_from_setup(setup) is None:
        return False, "missing_target"
    return True, "ok"


def select_entry_setup(symbol: str, summary: PatternEvaluationSummary, session: str):
    """Apply the same contract and hierarchy before trigger calculation and intent."""
    session = normalize_session_label(session) or "RTH_OPEN"
    detected_setups = []
    for setup in summary.all_results:
        if getattr(setup, "detected", None) is not True:
            continue
        # Validate before ranking and the early PAPER intent return.
        if validated_confidence(getattr(setup, "confidence", None)) is None:
            print(f"[ROSS][SETUP][DROP] symbol={symbol} reason=invalid_confidence")
            continue
        entry_ok, drop_reason = validate_entry_contract(setup)
        if not entry_ok:
            if "risk_off" in drop_reason:
                print(
                    "[ROSS][DECISION][RISK_OFF] "
                    f"symbol={symbol} setup={getattr(setup, 'pattern_name', None)}"
                )
            print(
                "[ROSS][SETUP][DROP] "
                f"symbol={symbol} setup={getattr(setup, 'pattern_name', None)} reason={drop_reason}"
            )
            continue
        detected_setups.append(setup)
    best_setup = select_dominant_setup(session, detected_setups)
    if best_setup is None and detected_setups:
        print(
            "[ROSS][FALLBACK_SELECTION] "
            f"symbol={symbol} reason=NO_DOMINANT_SETUP_USING_HIGHEST_CONFIDENCE"
        )
        best_setup = sorted(
            detected_setups,
            key=lambda s: getattr(s, "confidence", 0),
            reverse=True,
        )[0]
    return best_setup


def build_trade_intents(
    strategy_id: str,
    symbol: str,
    summary: PatternEvaluationSummary,
    config: IntentPolicyConfig | None = None,
    system_health_degraded: bool = False,
    trigger_ready_now: bool | None = None,
    session: str | None = None,
) -> List[TradeIntent]:
    _ = system_health_degraded
    config = config or IntentPolicyConfig()
    validation_session_override_enabled = (
        bool(config.validation_session_override)
        if config.validation_session_override is not None
        else _env_flag_enabled("VALIDATION_SESSION_OVERRIDE", default=False)
    )
    run_mode = str(
        os.getenv("RUN_MODE_EFFECTIVE")
        or os.getenv("RUN_MODE")
        or "UNKNOWN"
    ).upper()
    paper_after_hours_override_enabled = _env_flag_enabled(
        "ALLOW_PAPER_AFTER_HOURS_INTENTS",
        default=False,
    )
    paper_after_hours_allowed_setups = _env_allowed_setup_families()
    print(
        "[ROSS][INPUT] "
        f"symbol={symbol} strategy={strategy_id} setup_candidates={len(summary.all_results)} "
        f"conflict_flag={str(bool(summary.conflict_flag)).lower()} trigger_ready_override={trigger_ready_now}"
    )
    intents: List[TradeIntent] = []
    if summary.conflict_flag and not config.debug_force_execution:
        print(f"[ROSS][BLOCKER] symbol={symbol} blocker=NO_SETUP_DETECTED reason=CONFLICT_FLAG")
        return intents

    session_raw = session if session is not None else "RTH_OPEN"
    session = normalize_session_label(session_raw) or "RTH_OPEN"
    display_session = "AFTER" if session in {"AH", "AFTER_HOURS"} else session
    session_is_invalid = session not in ALLOWED_SESSIONS
    effective_session = session

    selection_session = effective_session if session_is_invalid and validation_session_override_enabled else session
    best_setup = select_entry_setup(symbol, summary, selection_session)
    print(
        "[ROSS][DEBUG][SETUP_SELECTION] "
        f"symbol={symbol} "
        f"original_session={session} "
        f"selection_session={selection_session} "
        f"override_session={effective_session} "
        f"selected={getattr(best_setup, 'pattern_name', None)}"
    )
    if best_setup is None:
        print(
            "[ROSS][SETUP_RESULT] "
            f"symbol={symbol} setup_families=[] detected=['NONE']"
        )
        print(f"[ROSS][DECISION][NO_TRADE] symbol={symbol} reason=no_valid_setup")
        print(f"[ROSS][INTENT_RESULT] symbol={symbol} outcome=NOT_CREATED reason=NO_TRIGGER_OR_SETUP")
        print(f"[ROSS][BLOCKER] symbol={symbol} blocker=NO_SETUP_DETECTED reason=NO_TRIGGER_OR_SETUP")
        return intents

    if trigger_ready_now is True:
        # The orchestrator computes this flag for the summary winner. Re-ranking
        # or dropping that candidate cannot transfer its trigger to a different one.
        owner = getattr(summary, "best_long_setup", None)
        if owner is None:
            owner = getattr(summary, "best_short_setup", None)
        if owner is None and len(summary.all_results) == 1:
            owner = summary.all_results[0]
        if owner is not best_setup:
            print(f"[ROSS][BLOCKER] symbol={symbol} reason=TRIGGER_OWNER_MISMATCH")
            return intents

    setup_name = str(getattr(best_setup, "pattern_name", "") or "").upper()
    session_is_after = session in {"AH", "AFTER", "AFTER_HOURS"}
    paper_after_hours_override_active = (
        run_mode == "PAPER"
        and session_is_after
        and paper_after_hours_override_enabled
        and setup_name in paper_after_hours_allowed_setups
    )
    # FIRST: handle paper after-hours override (highest priority)
    if paper_after_hours_override_active:
        print(
            "[ROSS][SESSION_POLICY_OVERRIDE] "
            f"symbol={symbol} mode=PAPER session=AFTER setup={setup_name} reason=paper_after_hours_validation"
        )
        effective_session = "AFTER"
    # SECOND: validation override
    elif session_is_invalid and validation_session_override_enabled:
        print(
            "[ROSS][SESSION_OVERRIDE] "
            f"symbol={symbol} session={session} mode={run_mode} reason=VALIDATION_MODE override=ENABLED"
        )
        effective_session = "PRE"
    # THIRD: enforce normal session rules
    elif session_is_invalid:
        if run_mode == "LIVE" and session_is_after:
            print(f"[ROSS][BLOCKER] symbol={symbol} blocker=SESSION_INVALID reason=AH_LIVE_POLICY")
        else:
            print(f"[ROSS][BLOCKER] symbol={symbol} blocker=SESSION_INVALID reason={session}")
        print(
            "[ROSS][TRIGGER_AUTHORITY] "
            f"symbol={symbol} decision=BLOCK block_reason=BLOCKED_BY_POLICY session={display_session}"
        )
        return intents
    # ELSE: valid session
    else:
        effective_session = session

    valid_trade = (
        best_setup is not None
        and trigger_ready_now is True
    )
    print(
        "[ROSS][INTENT_DECISION] "
        f"symbol={symbol} "
        f"setup={getattr(best_setup, 'pattern_name', None)} "
        f"trigger_ready={trigger_ready_now} "
        f"mode={run_mode} "
        f"valid_trade={valid_trade}"
    )
    print(
        "[ROSS][DECISION][ENTRY_READY] "
        f"symbol={symbol} setup={getattr(best_setup, 'pattern_name', None)}"
    )

    print(
        "[ROSS][HIERARCHY] "
        f"symbol={symbol} session={session} "
        f"selected={best_setup.pattern_name} "
        f"confidence={getattr(best_setup, 'confidence', None)}"
    )

    def create_intent_from_setup(setup) -> TradeIntent:
        direction = (
            IntentDirection.LONG if setup.direction == Direction.LONG else IntentDirection.SHORT
        )
        intent_id = f"{strategy_id}:{symbol}:{setup.pattern_name.replace(' ', '_')}"
        invalidations = []
        if summary.veto_flags:
            invalidations.append("veto_flags_present")
        return TradeIntent(
            intent_id=intent_id,
            symbol=symbol,
            direction=direction,
            entry_model=setup.entry_zone or "Breakout trigger",
            stop_model=setup.stop_suggestion or "Structure-based stop",
            target_model=_target_model_from_setup(setup),
            time_in_force_policy=TimeInForcePolicy.DAY,
            invalidations=invalidations,
            rationale_text=setup.rationale_text or "Debug-forced Ross Momentum intent.",
            risk_flags=setup.risk_flags,
            validation_override=bool(validation_session_override_enabled and session_is_invalid),
        )

    if run_mode == "PAPER" and valid_trade:
        if session_is_after and paper_after_hours_override_active:
            print(
                "[ROSS][TRIGGER_AUTHORITY] "
                f"symbol={symbol} decision=ALLOW block_reason=NONE session={display_session} override=paper_after_hours_validation"
            )
        print(
            "[ROSS][OVERRIDE][PAPER_MODE] "
            f"symbol={symbol} forcing_intent_creation reason=VALID_SETUP_AND_TRIGGER"
        )

        intent = create_intent_from_setup(best_setup)
        if intent.validation_override:
            print(
                "[INTENT][OVERRIDE] "
                f"symbol={symbol} session={session} reason=SESSION_OVERRIDE"
            )
        print(
            "[ROSS][INTENT_DECISION] "
            f"symbol={symbol} "
            f"setup={getattr(best_setup, 'pattern_name', None)} "
            f"trigger_ready={trigger_ready_now} "
            f"mode={run_mode} "
            "intent_forced=True"
        )
        print(f"[ROSS][INTENT_RESULT] symbol={symbol} outcome=CREATED reason=PAPER_MODE_FORCED_INTENT")
        return [intent]

    candidate_setups = [best_setup]
    guaranteed_intent_required = False
    detected_names = [setup.pattern_name for setup in candidate_setups if setup is not None and bool(setup.detected)]
    print(
        "[ROSS][SETUP_RESULT] "
        f"symbol={symbol} setup_families={[setup.pattern_name for setup in candidate_setups if setup is not None]} "
        f"detected={detected_names or ['NONE']}"
    )
    for setup in candidate_setups:
        if setup is None:
            continue
        pattern_detected = bool(setup.detected)
        confirmation_passed = setup.confidence >= config.min_confidence
        trigger_fired = trigger_ready_now is True if trigger_ready_now is not None else bool(setup.entry_zone)
        if trigger_fired:
            guaranteed_intent_required = True
        if session_is_after and paper_after_hours_override_active and valid_trade:
            decision = "ALLOW"
            block_reason = "NONE"
            trigger_authority_extra = " override=paper_after_hours_validation"
        elif valid_trade:
            decision = "ALLOW"
            block_reason = "NONE"
            trigger_authority_extra = ""
        else:
            decision = "EVALUATE"
            block_reason = None
            trigger_authority_extra = ""
        # `setup.risk_flags` can contain advisory warnings that do not block final
        # risk approval; only explicit veto flags should produce a risk-stage negative.
        risk_precheck_ok = not bool(summary.veto_flags)
        dq_ok = not bool(setup.data_quality_flags)
        if run_mode == "LIVE":
            # enforce all existing policy gates strictly
            pass
        if not dq_ok and config.debug_force_execution:
            print(f"[DQ_OVERRIDE] symbol={symbol} dq was bypassed")
            dq_ok = True
        print(
            "[ROSS][TRIGGER_AUTHORITY] "
            f"symbol={symbol} decision={decision} block_reason={block_reason} session={display_session}{trigger_authority_extra}"
        )
        pre_intent_execution_ready = (
            pattern_detected
            and trigger_fired
            and risk_precheck_ok
            and dq_ok
        )
        if not trigger_fired:
            print(f"[ROSS][TRIGGER_RESULT] symbol={symbol} outcome=NOT_FIRED reason=TRIGGER_NOT_READY")
            print(
                f"[STRATEGY_TRACE] symbol={symbol} "
                f"pattern_detected={pattern_detected} "
                f"confirmation_passed={confirmation_passed} "
                f"trigger_fired={trigger_fired} "
                f"risk_precheck_ok={risk_precheck_ok} "
                f"dq_ok={dq_ok} "
                "execution_candidate_ready=false"
            )
            continue
        if not pattern_detected:
            print(f"[ROSS][TRIGGER_RESULT] symbol={symbol} outcome=FIRED reason=PATTERN_NOT_DETECTED")
            print(
                f"[STRATEGY_TRACE] symbol={symbol} "
                "pattern_detected=false "
                f"confirmation_passed={confirmation_passed} "
                "trigger_fired=true "
                f"risk_precheck_ok={risk_precheck_ok} "
                f"dq_ok={dq_ok} "
                "execution_candidate_ready=false"
            )
            continue
        intent = create_intent_from_setup(setup)
        if intent.validation_override:
            print(
                "[INTENT][OVERRIDE] "
                f"symbol={symbol} session={session} reason=SESSION_OVERRIDE"
            )
        intents.append(intent)
        execution_ready = pre_intent_execution_ready and bool(intents)
        print(
            f"[STRATEGY_TRACE] symbol={symbol} "
            f"pattern_detected={pattern_detected} "
            f"confirmation_passed={confirmation_passed} "
            f"trigger_fired={trigger_fired} "
            f"risk_precheck_ok={risk_precheck_ok} "
            f"dq_ok={dq_ok} "
            f"execution_candidate_ready={execution_ready}"
        )
        print(f"[ROSS][TRIGGER_RESULT] symbol={symbol} outcome=FIRED reason=TRIGGER_READY")
        print(
            "[INTENT][CREATE] "
            f"symbol={symbol} "
            f"entry={setup.entry_zone or 'Breakout trigger'} "
            "trigger=TRUE"
        )
        print(
            f"[INTENT_CREATED] symbol={symbol} risk_precheck_ok={risk_precheck_ok} execution_candidate_ready={execution_ready}"
        )
        print(f"[ROSS][INTENT_RESULT] symbol={symbol} outcome=CREATED reason=INTENT_CREATED")

    if guaranteed_intent_required and not intents:
        print(f"[ROSS][INTENT_RESULT] symbol={symbol} outcome=NOT_CREATED reason=TRIGGER_WITHOUT_INTENT")
        print(f"[ROSS][BLOCKER] symbol={symbol} blocker=TRIGGER_FIRED_NO_INTENT reason=TRIGGER_WITHOUT_INTENT")
        print("[CRITICAL] TRIGGER WITHOUT INTENT — PIPELINE FAILURE")
    elif not intents:
        print(f"[ROSS][INTENT_RESULT] symbol={symbol} outcome=NOT_CREATED reason=NO_TRIGGER_OR_SETUP")
        print(f"[ROSS][BLOCKER] symbol={symbol} blocker=NO_SETUP_DETECTED reason=NO_TRIGGER_OR_SETUP")

    return intents


def _sample_inputs(symbol: str) -> PatternInputs:
    candles = []
    for idx in range(8):
        base = 10 + idx * 0.2
        candles.append(
            Candle(
                open=base,
                high=base + 0.1,
                low=base - 0.1,
                close=base + 0.05,
                volume=1000 + idx * 100,
            )
        )
    indicators = IndicatorSet(ema9=11.0, ema20=10.8, vwap=10.9)
    levels = LevelSet(premarket_high=11.1, hod=11.5, prior_close=9.8)
    liquidity = LiquidityContext(spread=0.02, float_millions=18.0, rvol=2.2)
    return PatternInputs(
        symbol=symbol,
        timeframe="1m",
        candles=candles,
        session_context=SessionContext.PRE,
        levels=levels,
        indicators=indicators,
        liquidity_context=liquidity,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Ross Momentum decision policy")
    parser.add_argument("--mode", default="SIM")
    parser.add_argument("--cycles", type=int, default=1)
    args = parser.parse_args()

    evaluator = PatternEvaluator()
    inputs = _sample_inputs("TEST")
    summary = evaluator.evaluate([inputs])
    intents = build_trade_intents("RossMomentumStrategy", "TEST", summary)
    print(f"[STRATEGY] intents={len(intents)}")
    for intent in intents:
        print(
            f"[INTENT] {intent.symbol} setup={intent.intent_id} side={intent.direction.value} "
            f"stop={intent.stop_model} rationale={intent.rationale_text}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
