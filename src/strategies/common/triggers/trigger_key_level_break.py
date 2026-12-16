"""Shared trigger evaluator for KEY_LEVEL_BREAK family."""

from __future__ import annotations

from src.strategies.common.triggers.execution_cross import (
    execution_cross_candle_rejection,
    execution_occurrence_context,
)
from src.strategies.common.watchlist_measurement import finite_measurement


def _read(obj, field: str):
    if isinstance(obj, dict):
        return obj.get(field)
    return getattr(obj, field, None)


def evaluate_key_level_break_trigger(pattern_result, inputs):
    payload = pattern_result if isinstance(pattern_result, dict) else {}
    levels = inputs if isinstance(inputs, dict) else {}
    candles = list(levels.get("candles") or [])
    if len(candles) < 2:
        return {
            "trigger_type": "XL_KEY_LEVEL_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
        }

    stream = payload.get("execution_stream")
    canonical, occurrence_rejection = execution_occurrence_context(payload)
    if occurrence_rejection or canonical or isinstance(stream, dict):
        rejection = occurrence_rejection or execution_cross_candle_rejection(
            candles, stream, canonical=canonical)
        if rejection:
            return {"trigger_type": "XL_KEY_LEVEL_BREAK", "trigger_state": "BLOCKED",
                    "trigger_ready_now": False, "trigger_reason": "key_level_break_" + rejection.lower()}

    trigger_level = finite_measurement(payload.get("trigger_level"))
    if trigger_level is None or trigger_level <= 0:
        return {
            "trigger_type": "XL_KEY_LEVEL_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_trigger_level",
        }

    stop = finite_measurement(payload.get("stop_level"))
    invalidation = finite_measurement(payload.get("invalidation_level"))
    for name, value in (("stop_level", stop), ("invalidation_level", invalidation)):
        if payload.get(name) is not None and (value is None or value <= 0):
            return {"trigger_type": "XL_KEY_LEVEL_BREAK", "trigger_state": "BLOCKED",
                    "trigger_ready_now": False, "trigger_reason": "invalid_risk_geometry"}

    last = candles[-1]
    prev = candles[-2]
    last_close = finite_measurement(_read(last, "close"))
    last_high = finite_measurement(_read(last, "high"))
    prev_close = finite_measurement(_read(prev, "close"))
    if last_close is None or prev_close is None or last_high is None:
        return {
            "trigger_type": "XL_KEY_LEVEL_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_price_fields",
        }

    if min(prev_close, last_close) <= 0 or last_close > last_high:
        return {"trigger_type": "XL_KEY_LEVEL_BREAK", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "invalid_price_fields"}

    # Optional volume may be absent, but malformed values cannot bypass confirmation.
    raw_volumes = (_read(prev, "volume"), _read(last, "volume"))
    prev_volume, last_volume = map(finite_measurement, raw_volumes)
    if any(raw is not None and (value is None or value < 0)
           for raw, value in zip(raw_volumes, (prev_volume, last_volume))):
        return {"trigger_type": "XL_KEY_LEVEL_BREAK", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "invalid_volume_fields"}

    level_type = (payload.get("setup_metadata") or {}).get("level_type") or payload.get("level_type")
    selected_level_source = (payload.get("setup_metadata") or {}).get("selected_level_source")

    broke_now = prev_close <= trigger_level and last_close > trigger_level and last_high >= trigger_level
    volume_ok = True
    if last_volume is not None and prev_volume is not None:
        volume_ok = last_volume >= prev_volume

    fired = broke_now and volume_ok
    state = "FIRED" if fired else "ARMED"
    reason = "key_level_break_confirmed" if fired else "awaiting_decisive_break_and_acceptance"
    trigger = {
        "trigger_type": "XL_KEY_LEVEL_BREAK",
        "trigger_state": state,
        "trigger_ready_now": fired,
        "trigger_reason": reason,
        "trigger_level": trigger_level,
        "trigger_price_reference": trigger_level,
        "invalidation_price_reference": invalidation or trigger_level,
        "stop_level": stop,
        "level_type": level_type,
        "selected_level_source": selected_level_source,
    }
    print(
        "[TRIGGER][KEY_LEVEL_BREAK] "
        f"fired={fired} level={trigger_level} reason={reason} level_type={level_type}"
    )
    return trigger
