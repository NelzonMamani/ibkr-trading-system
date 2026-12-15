"""Shared trigger evaluator for CUP_HANDLE family."""

from __future__ import annotations

from datetime import datetime

from src.strategies.common.triggers.execution_cross import execution_cross_candle_rejection
from src.strategies.common.watchlist_measurement import finite_measurement


def evaluate_cup_handle_trigger(pattern_result, inputs):
    payload = pattern_result if isinstance(pattern_result, dict) else {}
    candles = list((inputs or {}).get("candles") or [])
    trigger_level = finite_measurement(payload.get("trigger_level"))
    stop_level = finite_measurement(payload.get("stop_level"))
    invalidation_level = finite_measurement(payload.get("invalidation_level"))
    if payload.get("invalidation_level") is None:
        invalidation_level = stop_level
    if payload.get("stop_level") is None:
        stop_level = invalidation_level

    base = {
        "trigger_type": "XL_CUP_HANDLE_BREAK",
        "trigger_price_reference": trigger_level,
        "invalidation_price_reference": invalidation_level,
        "trigger_level": trigger_level,
        "stop_level": stop_level,
    }
    if not candles:
        out = {
            **base,
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
            "trigger_quality_flags": ["BLOCKED"],
        }
        print(f"[TRIGGER][CUP_HANDLE] fired=False reason={out['trigger_reason']}")
        return out
    if trigger_level is None or trigger_level <= 0:
        out = {
            **base,
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_trigger_level",
            "trigger_quality_flags": ["BLOCKED"],
        }
        print(f"[TRIGGER][CUP_HANDLE] fired=False reason={out['trigger_reason']}")
        return out

    for field, value in (("stop_level", stop_level), ("invalidation_level", invalidation_level)):
        if payload.get(field) is not None and (value is None or not 0 < value < trigger_level):
            return {**base, "trigger_state": "BLOCKED", "trigger_ready_now": False,
                    "trigger_reason": "cup_handle_invalid_" + field, "trigger_quality_flags": ["BLOCKED"]}

    stream = payload.get("execution_stream")
    indexed = "canonical_result_index" in payload
    if indexed and (payload.get("source") != "canonical_pattern_result"
                    or type(payload["canonical_result_index"]) is not int
                    or payload["canonical_result_index"] < 0):
        return {**base, "trigger_state": "BLOCKED", "trigger_ready_now": False,
                "trigger_reason": "cup_handle_invalid_occurrence", "trigger_quality_flags": ["BLOCKED"]}
    canonical = indexed or ("execution_stream" in payload and payload.get("source") == "canonical_pattern_result")
    if canonical or isinstance(stream, dict):
        rejection = execution_cross_candle_rejection(candles, stream, canonical=canonical)
        if rejection:
            return {**base, "trigger_state": "BLOCKED", "trigger_ready_now": False,
                "trigger_reason": "cup_handle_" + rejection.lower(), "trigger_quality_flags": ["BLOCKED"]}

    last = candles[-1]
    metadata = payload.get("setup_metadata")
    # Native Ross occurrences carry an index. Component-only calls may lack
    # a detector, but a supplied completion witness must always be checked.
    if canonical and ("canonical_result_index" in payload
                      or isinstance(metadata, dict) and "structure_completed_at" in metadata):
        stamp = metadata.get("structure_completed_at") if isinstance(metadata, dict) else None
        try:
            completed = datetime.fromisoformat(stamp)
        except (ValueError, TypeError):
            completed = None
        start = last["timestamp"] if isinstance(last, dict) else last.timestamp
        if completed is None or completed.utcoffset() is None or start < completed:
            return {**base, "trigger_state": "BLOCKED", "trigger_ready_now": False,
                    "trigger_reason": "cup_handle_unconfirmed_structure",
                    "trigger_quality_flags": ["BLOCKED"]}
    prev = candles[-2] if len(candles) > 1 else None
    last_close = finite_measurement(last.get("close") if isinstance(last, dict) else getattr(last, "close", None))
    last_high = finite_measurement(last.get("high") if isinstance(last, dict) else getattr(last, "high", None))
    prev_close = finite_measurement(prev.get("close") if isinstance(prev, dict) else getattr(prev, "close", None))
    if last_close is None or last_high is None:
        out = {
            **base,
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_price_fields",
            "trigger_quality_flags": ["BLOCKED"],
        }
        print(f"[TRIGGER][CUP_HANDLE] fired=False reason={out['trigger_reason']}")
        return out

    fired = bool(prev_close is not None and prev_close <= trigger_level and last_close > trigger_level and last_high >= trigger_level)
    out = {
        **base,
        "trigger_state": "FIRED" if fired else "ARMED",
        "trigger_ready_now": fired,
        "trigger_reason": "cup_handle_break_confirmed" if fired else "awaiting_cup_handle_break",
        "trigger_quality_flags": [],
    }
    print(f"[TRIGGER][CUP_HANDLE] fired={fired} reason={out['trigger_reason']}")
    return out
