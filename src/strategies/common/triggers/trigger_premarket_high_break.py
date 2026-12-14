"""Shared trigger evaluator for PREMARKET_HIGH_BREAK family."""

from __future__ import annotations

from datetime import datetime
from math import isfinite

from src.strategies.common.triggers.execution_cross import execution_cross_candle_rejection
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


def _safe_float(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) and number > 0 else None


def _read(obj, field: str):
    if isinstance(obj, dict):
        return obj.get(field)
    return getattr(obj, field, None)


def evaluate_premarket_high_break_trigger(pattern_result, inputs):
    payload = pattern_result if isinstance(pattern_result, dict) else {}
    candles = list((inputs or {}).get("candles") or [])
    trigger_level = _safe_float(payload.get("trigger_level"))
    invalidation_level = _safe_float(payload.get("invalidation_level"))

    invalid_stop = payload.get("invalidation_level") is not None and invalidation_level is None
    if trigger_level is None or invalid_stop:
        out = {
            "trigger_type": "XL_PREMARKET_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_trigger_level" if trigger_level is None else "invalid_invalidation_level",
            "trigger_price_reference": None,
            "invalidation_price_reference": invalidation_level,
        }
        print(f"[TRIGGER][PMH_BREAK] fired=False reason={out['trigger_reason']}")
        return out

    if len(candles) < 2:
        out = {
            "trigger_type": "XL_PREMARKET_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
            "trigger_price_reference": trigger_level,
            "invalidation_price_reference": invalidation_level or trigger_level,
        }
        print(f"[TRIGGER][PMH_BREAK] fired=False reason={out['trigger_reason']}")
        return out

    canonical = payload.get("source") == "canonical_pattern_result"
    stream = payload.get("execution_stream")
    if canonical:
        rejection = execution_cross_candle_rejection(candles, stream, canonical=True)
    else:
        rejection = abcd_candle_rejection(candles,
            observed_at_utc=stream.get("observed_at_utc") if isinstance(stream, dict) else None)
    missing_cross = rejection == "EXECUTION_CROSS_HISTORY_MISSING"
    if rejection and not missing_cross:
        return {"trigger_type": "XL_PREMARKET_HIGH_BREAK", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "pmh_" + rejection.lower(),
                "trigger_price_reference": trigger_level, "invalidation_price_reference": invalidation_level}

    last = candles[-1]
    prev = candles[-2]
    metadata = payload.get("setup_metadata")
    coverage_end = None
    if canonical and isinstance(metadata, dict) and "premarket_reference" in metadata:
        reference = metadata["premarket_reference"]
        stamp = reference.get("coverage_end") if isinstance(reference, dict) else None
        try:
            coverage_end = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            coverage_end = None
        if coverage_end is None or coverage_end.utcoffset() is None:
            reason = "pmh_missing_reference_coverage_end"
        elif _read(last, "timestamp") < coverage_end:
            # A bar inside the measurement cannot break a level it helped set.
            reason = "pmh_execution_precedes_completed_reference"
        else:
            reason = None
        if reason:
            return {"trigger_type": "XL_PREMARKET_HIGH_BREAK", "trigger_state": "BLOCKED",
                    "trigger_ready_now": False, "trigger_reason": reason,
                    "trigger_price_reference": trigger_level, "invalidation_price_reference": invalidation_level}
    last_close = _safe_float(_read(last, "close"))
    prev_close = _safe_float(_read(prev, "close"))
    last_low = _safe_float(_read(last, "low"))
    prev_low = _safe_float(_read(prev, "low"))

    if last_close is None or prev_close is None:
        out = {
            "trigger_type": "XL_PREMARKET_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_price_fields",
            "trigger_price_reference": trigger_level,
            "invalidation_price_reference": invalidation_level or trigger_level,
        }
        print(f"[TRIGGER][PMH_BREAK] fired=False reason={out['trigger_reason']}")
        return out

    current_reclaim = last_low is not None and last_low < trigger_level < last_close
    if missing_cross and not current_reclaim:
        return {"trigger_type": "XL_PREMARKET_HIGH_BREAK", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "pmh_execution_cross_history_missing",
                "trigger_price_reference": trigger_level, "invalidation_price_reference": invalidation_level}
    # A previous close can establish the baseline for a new cross. Its low
    # can witness a reclaim only after the referenced measurement ends.
    previous_reclaim = (prev_low is not None and prev_low < trigger_level < last_close
                        and (coverage_end is None or _read(prev, "timestamp") >= coverage_end))
    reclaim_detected = current_reclaim or previous_reclaim
    fire_break = not missing_cross and last_close > trigger_level and prev_close <= trigger_level
    hold_above = last_close >= trigger_level and prev_close >= trigger_level
    fired = fire_break or reclaim_detected
    armed = hold_above and not fired
    if fire_break:
        reason = "pmh_break_confirmed"
    elif reclaim_detected:
        reason = "pmh_reclaim_confirmed"
    elif hold_above:
        reason = "pmh_holding_above_level"
    else:
        reason = "awaiting_pmh_acceptance"

    out = {
        "trigger_type": "XL_PREMARKET_HIGH_BREAK",
        "trigger_state": "FIRED" if fired else "ARMED",
        "trigger_ready_now": fired,
        "trigger_reason": reason,
        "trigger_price_reference": trigger_level,
        "invalidation_price_reference": invalidation_level or trigger_level,
        "trigger_level": trigger_level,
        "trigger_armed": armed,
    }
    print(f"[TRIGGER][PMH_BREAK] fired={fired} reason={reason}")
    return out
