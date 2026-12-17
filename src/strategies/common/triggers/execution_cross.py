"""Validate the two execution candles that witness a canonical price cross."""

from __future__ import annotations

from datetime import timedelta, timezone

from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


def execution_occurrence_context(payload):
    """Keep indexed detector output bound to canonical timing evidence."""
    if not isinstance(payload, dict):
        return False, None
    indexed = "canonical_result_index" in payload
    ross_authority = payload.get("ross_occurrence_authority") is True
    if indexed or ross_authority:
        index = payload.get("canonical_result_index")
        if (type(index) is not int or index < 0
                or payload.get("source") != "canonical_pattern_result"):
            return False, "INVALID_OCCURRENCE"
        if not isinstance(payload.get("execution_stream"), dict):
            return False, "INVALID_EXECUTION_CONTEXT"
    return True, None


def native_cross_rejection(candles, payload, *, validate_legacy_candles=False):
    """Check occurrence authority before applying the legacy no-stream path."""
    _, rejection = execution_occurrence_context(payload)
    if rejection:
        return rejection
    stream = payload.get("execution_stream")
    canonical = "execution_stream" in payload and payload.get("source") == "canonical_pattern_result"
    if canonical or isinstance(stream, dict) or validate_legacy_candles:
        return execution_cross_candle_rejection(candles, stream, canonical=canonical)
    return None


def execution_cross_candle_rejection(candles, stream, *, canonical: bool):
    has_stream = isinstance(stream, dict)
    if canonical and not has_stream:
        return "INVALID_EXECUTION_CONTEXT"
    rejection = abcd_candle_rejection(candles,
        observed_at_utc=stream.get("observed_at_utc") if has_stream else None,
        require_clock=has_stream)
    if rejection or not canonical:
        return rejection
    try:
        timeframe = resolve_intraday_timeframe_request(
            timeframe=stream.get("execution_trigger_timeframe"), requested_bars=2)
    except ValueError:
        return "INVALID_EXECUTION_TIMEFRAME"
    if len(candles) < 2:
        return "EXECUTION_CROSS_HISTORY_MISSING"
    previous, current = [
        (candle["timestamp"] if isinstance(candle, dict) else candle.timestamp).astimezone(timezone.utc)
        for candle in candles[-2:]
    ]
    if current - previous != timedelta(seconds=timeframe.bar_seconds):
        return "EXECUTION_CROSS_HISTORY_MISSING"
    return None
