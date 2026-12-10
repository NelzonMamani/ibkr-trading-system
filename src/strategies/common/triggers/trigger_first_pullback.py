"""Shared trigger evaluator for FIRST_PULLBACK family."""

from __future__ import annotations

from datetime import datetime

from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


def _safe_float(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def evaluate_first_pullback_trigger(pattern_result, inputs):
    levels = inputs if isinstance(inputs, dict) else {}
    candles = list(levels.get("candles") or [])
    if not candles:
        payload = {
            "trigger_type": "PULLBACK_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
        }
        print(f"[TRIGGER] FIRST_PULLBACK state={payload['trigger_state']} reason={payload['trigger_reason']}")
        return payload

    result_payload = pattern_result if isinstance(pattern_result, dict) else {}
    stream = result_payload.get("execution_stream")
    canonical = result_payload.get("source") == "canonical_pattern_result"
    last = candles[-1]
    rejection = None
    if canonical and not isinstance(stream, dict):
        rejection = "INVALID_EXECUTION_CONTEXT"
    elif isinstance(stream, dict):
        rejection = abcd_candle_rejection(candles, observed_at_utc=stream.get("observed_at_utc"), require_clock=True)
    if not rejection and canonical and type(result_payload.get("canonical_result_index")) is int:
        # Ross V1 binds a native registry occurrence. The opening-drive replay
        # also calls this evaluator, with its own structural authority.
        metadata = result_payload.get("setup_metadata")
        stamp = metadata.get("structure_completed_at") if isinstance(metadata, dict) else None
        try:
            completed_at = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            completed_at = None
        start = last["timestamp"] if isinstance(last, dict) else last.timestamp
        if completed_at is None or completed_at.utcoffset() is None:
            rejection = "structure_completion_missing"
        elif start < completed_at:
            rejection = "execution_precedes_completed_structure"
    if rejection:
        return {"trigger_type": "PULLBACK_HIGH_BREAK", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "first_pullback_" + rejection.lower()}
    trigger_level = _safe_float(result_payload.get("trigger_level"))
    if trigger_level is None:
        payload = {
            "trigger_type": "PULLBACK_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_trigger_level",
        }
        print(f"[TRIGGER] FIRST_PULLBACK state={payload['trigger_state']} reason={payload['trigger_reason']}")
        return payload

    last_close = _safe_float(last.get("close") if isinstance(last, dict) else getattr(last, "close", None))
    last_high = _safe_float(last.get("high") if isinstance(last, dict) else getattr(last, "high", None))
    if last_close is None and last_high is None:
        payload = {
            "trigger_type": "PULLBACK_HIGH_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_price_fields",
        }
        print(f"[TRIGGER] FIRST_PULLBACK state={payload['trigger_state']} reason={payload['trigger_reason']}")
        return payload

    fired = (
        last_close is not None
        and last_high is not None
        and last_close > trigger_level
        and last_high >= trigger_level
    )

    payload = {
        "trigger_type": "PULLBACK_HIGH_BREAK",
        "trigger_state": "FIRED" if fired else "ARMED",
        "trigger_ready_now": fired,
        "trigger_reason": "pullback_high_broken" if fired else "awaiting_pullback_break",
    }
    print(f"[TRIGGER] FIRST_PULLBACK state={payload['trigger_state']} reason={payload['trigger_reason']}")
    return payload
