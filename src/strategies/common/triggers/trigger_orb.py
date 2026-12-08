"""Shared trigger evaluator for ORB family."""

from __future__ import annotations

from datetime import datetime, timedelta

from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.utils.time_utils import to_ny_time


def _safe_float(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _value(candle, field):
    return candle.get(field) if isinstance(candle, dict) else getattr(candle, field, None)


def _is_completed_retest(candles, stream, range_high):
    if len(candles) < 2 or not isinstance(stream, dict):
        return False
    previous, current = candles[-2:]
    # The caller has already validated the timestamped execution stream and OHLC.
    if not (_value(previous, "close") > range_high >= _value(current, "low")):
        return False
    try:
        timeframe = resolve_intraday_timeframe_request(
            timeframe=stream.get("execution_trigger_timeframe"), requested_bars=2)
    except ValueError:
        return False
    observed_at = stream["observed_at_utc"]
    if isinstance(observed_at, str):
        observed_at = datetime.fromisoformat(observed_at)
    previous_time, current_time = (_value(bar, "timestamp") for bar in (previous, current))
    bar_width = timedelta(seconds=timeframe.bar_seconds)
    opening_range_end = to_ny_time(observed_at).replace(hour=9, minute=35, second=0, microsecond=0)
    return (previous_time >= opening_range_end and current_time - previous_time == bar_width
            and current_time + bar_width <= observed_at)


def evaluate_orb_trigger(pattern_result, inputs):
    levels = inputs if isinstance(inputs, dict) else {}
    candles = list(levels.get("candles") or [])
    if not candles:
        return {
            "trigger_type": "XL_ORB_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
        }

    result_payload = pattern_result if isinstance(pattern_result, dict) else {}
    stream = result_payload.get("execution_stream")
    if isinstance(stream, dict):
        rejection = abcd_candle_rejection(candles,
            observed_at_utc=stream.get("observed_at_utc"), require_clock=True)
        if rejection:
            return {
                "trigger_type": "XL_ORB_BREAK",
                "trigger_state": "BLOCKED",
                "trigger_ready_now": False,
                "trigger_reason": "orb_" + rejection.lower(),
            }
    orh = _safe_float(result_payload.get("trigger_level"))
    if orh is None:
        orh = _safe_float(
            result_payload.get("canonical_orh")
            or result_payload.get("orb_trigger_level")
            or result_payload.get("opening_range_high")
        )
    if orh is None:
        return {
            "trigger_type": "XL_ORB_BREAK",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_orh",
        }

    last = candles[-1]
    last_close = _safe_float(_value(last, "close"))
    last_high = _safe_float(_value(last, "high"))

    broke_and_held = last_high is not None and last_close is not None and last_high > orh and last_close > orh
    if broke_and_held:
        retest = _is_completed_retest(candles, stream, orh)
        return {
            "trigger_type": "XL_ORB_RETEST" if retest else "XL_ORB_BREAK",
            "trigger_state": "FIRED",
            "trigger_ready_now": True,
            "trigger_reason": "retest_and_reclaim_orh" if retest else "break_and_hold_above_orh",
        }

    return {
        "trigger_type": "XL_ORB_BREAK",
        "trigger_state": "ARMED",
        "trigger_ready_now": False,
        "trigger_reason": "orb_trigger_armed",
    }
