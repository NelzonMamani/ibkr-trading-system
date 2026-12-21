"""Shared trigger evaluator for ABCD continuation family."""

from __future__ import annotations

from datetime import datetime
from math import isfinite
from numbers import Real


def abcd_candle_rejection(candles, *, observed_at_utc=None, require_clock=False):
    """Bounded source/execution validity, reused by existing ABCD, GAP_GO and PMH owners."""
    if isinstance(observed_at_utc, str):
        try:
            observed_at_utc = datetime.fromisoformat(observed_at_utc)
        except ValueError:
            return "INVALID_CANDLE_TIMESTAMPS"
    if observed_at_utc is not None and (not isinstance(observed_at_utc, datetime)
                                       or observed_at_utc.utcoffset() is None):
        return "INVALID_CANDLE_TIMESTAMPS"
    if require_clock and observed_at_utc is None:
        return "INVALID_CANDLE_TIMESTAMPS"
    previous = None
    for candle in candles:
        read = candle.get if isinstance(candle, dict) else lambda key: getattr(candle, key, None)
        values = [read(key) for key in ("open", "high", "low", "close", "volume")]
        try:
            valid_values = all(isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)
                               for value in values)
        except OverflowError:
            return "INVALID_CANDLE_DATA"
        if not valid_values:
            return "INVALID_CANDLE_DATA"
        opening, high, low, close, volume = values
        if min(opening, high, low, close) <= 0 or volume < 0 or low > min(opening, close) or high < max(opening, close):
            return "INVALID_CANDLE_DATA"
        if observed_at_utc is not None:
            timestamp = read("timestamp")
            if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
                return "INVALID_CANDLE_TIMESTAMPS"
            if timestamp > observed_at_utc:
                return "FUTURE_CANDLE_DATA"
            if previous is not None and timestamp <= previous:
                return "INVALID_CANDLE_TIMESTAMPS"
            previous = timestamp
    return None


def _safe_float(value):
    try:
        if isinstance(value, bool) or value is None:
            return None
        parsed = float(value)
        return parsed if isfinite(parsed) and parsed > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def evaluate_abcd_continuation_trigger(pattern_result, inputs):
    levels = inputs if isinstance(inputs, dict) else {}
    candles = list(levels.get("candles") or [])
    if not candles:
        payload = {
            "trigger_type": "XL_ABCD_CONTINUATION",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_candles",
        }
        print(
            "[TRIGGER][ABCD][STATE] "
            f"state={payload['trigger_state']} reason={payload['trigger_reason']}"
        )
        return payload

    result_payload = pattern_result if isinstance(pattern_result, dict) else {}
    stream = result_payload.get("execution_stream")
    if "canonical_result_index" in result_payload or result_payload.get("ross_occurrence_authority") is True:
        # The canonical stream uses bar-start timestamps. A forming high or
        # provisional close cannot confirm an ABCD breakout.
        from src.strategies.common.triggers.execution_cross import native_cross_rejection
        from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
        from datetime import timezone
        from src.strategies.ross_momentum.policy.pattern_input_policy import PatternInputPolicy

        rejection = native_cross_rejection(candles, result_payload)
        if not rejection:
            period = resolve_intraday_timeframe_request(
                timeframe=stream["execution_trigger_timeframe"], requested_bars=2)
            at = stream["observed_at_utc"]
            if isinstance(at, str):
                at = datetime.fromisoformat(at)
            bar = candles[-1]
            opened = bar["timestamp"] if isinstance(bar, dict) else bar.timestamp
            age = (at.astimezone(timezone.utc) - opened.astimezone(timezone.utc)).total_seconds()
            if age < period.bar_seconds:
                rejection = "INCOMPLETE_EXECUTION_BAR"
            elif opened.microsecond or int(opened.timestamp()) % period.bar_seconds:
                rejection = "MISALIGNED_EXECUTION_BAR"
            # Production receives bounded snapshots, not a guaranteed
            # update each bucket. Use the same freshness limit as the
            # registry instead of imposing a second, shorter expiry.
            elif age > PatternInputPolicy.from_policy_v2().candle_freshness_seconds[period.logical_timeframe]:
                rejection = "STALE_EXECUTION_BAR"
        if rejection:
            return {"trigger_type": "XL_ABCD_CONTINUATION", "trigger_state": "BLOCKED",
                    "trigger_ready_now": False, "trigger_reason": "abcd_" + rejection.lower()}
    elif isinstance(stream, dict):
        rejection = abcd_candle_rejection(candles, observed_at_utc=stream.get("observed_at_utc"), require_clock=True)
        if rejection:
            return {"trigger_type": "XL_ABCD_CONTINUATION", "trigger_state": "BLOCKED",
                    "trigger_ready_now": False, "trigger_reason": "abcd_" + rejection.lower()}
    trigger_level = _safe_float(result_payload.get("trigger_level"))
    if trigger_level is None:
        payload = {
            "trigger_type": "XL_ABCD_CONTINUATION",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_trigger_level",
        }
        print(
            "[TRIGGER][ABCD][STATE] "
            f"state={payload['trigger_state']} reason={payload['trigger_reason']}"
        )
        return payload

    last = candles[-1]
    last_close = _safe_float(last.get("close") if isinstance(last, dict) else getattr(last, "close", None))
    last_high = _safe_float(last.get("high") if isinstance(last, dict) else getattr(last, "high", None))
    if last_close is None and last_high is None:
        payload = {
            "trigger_type": "XL_ABCD_CONTINUATION",
            "trigger_state": "BLOCKED",
            "trigger_ready_now": False,
            "trigger_reason": "missing_price_fields",
        }
        print(
            "[TRIGGER][ABCD][STATE] "
            f"state={payload['trigger_state']} reason={payload['trigger_reason']}"
        )
        return payload

    if last_close is not None and last_high is not None and last_close > last_high:
        return {"trigger_type": "XL_ABCD_CONTINUATION", "trigger_state": "BLOCKED",
                "trigger_ready_now": False, "trigger_reason": "abcd_close_above_high"}
    fired = bool(last_close is not None and last_high is not None and last_close > trigger_level and last_high >= trigger_level)
    a_price = _safe_float(result_payload.get("anchor_a_price"))
    b_price = _safe_float(result_payload.get("anchor_b_price"))
    c_price = _safe_float(result_payload.get("anchor_c_price"))
    retracement_pct = _safe_float(result_payload.get("retracement_pct"))
    d_projection = _safe_float(result_payload.get("d_projection"))
    payload = {
        "trigger_type": "XL_ABCD_CONTINUATION",
        "trigger_state": "FIRED" if fired else "ARMED",
        "trigger_ready_now": fired,
        "trigger_reason": "abcd_continuation_break_fired" if fired else "awaiting_abcd_continuation_break",
    }
    print(
        "[TRIGGER][ABCD][STATE] "
        f"state={payload['trigger_state']} reason={payload['trigger_reason']} "
        f"A={a_price} B={b_price} C={c_price} retracement={retracement_pct} "
        f"trigger={trigger_level} projection={d_projection}"
    )
    return payload
