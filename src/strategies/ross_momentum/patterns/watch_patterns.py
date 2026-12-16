"""Measure watch-only breakout candidates without runtime dispatch or order authority."""
from dataclasses import replace
from datetime import datetime, timedelta
from math import isfinite

from .pattern_inputs import PatternInputs
from .setup_fidelity import blocking_input_reason


def review_watch_patterns(result, inputs):
    """Review setup and execution evidence without creating intents."""
    from src.setup_engine.registry import build_tradeable_patterns
    from ..decision_policy import validate_entry_contract

    report = dict(status="INELIGIBLE", execution_allowed=False, detected=[],
                  trigger_candidates=[], rejected={})
    technical = (result.get("technical_review") is True
                 and result.get("decision") == "RECOVER_DATA"
                 and result.get("missing") == ["catalyst"] and not result.get("failed"))
    shadow = (result.get("shadow_focus") is True and not result.get("missing")
              and result.get("decision") in {"STRICT_WATCH", "CONTEXT_WATCH"})
    if (not (technical or shadow) or result.get("replay_status") != "EVALUATED"
            or result.get("watched") is not True or result.get("focused") is not False
            or not result.get("chart") or not isinstance(inputs, PatternInputs)
            or inputs.symbol != result.get("symbol") or inputs.primary_timeframe != "1m"
            or not isinstance(inputs.observed_at_utc, datetime)
            or inputs.observed_at_utc.utcoffset() is None
            or inputs.timeframe != "1m"
            or not inputs.timeframe_provenance
            or inputs.timeframe_provenance.get("1m") != "READ_ONLY_WATCH_COMPLETED"
            or not inputs.candles or inputs.candles != inputs.timeframe_candles.get("1m")
            or inputs.candles[-1].timestamp != inputs.observed_at_utc.replace(
                second=0, microsecond=0) - timedelta(minutes=1)
            or any(flag != "NEWS_DELAYED" or not technical for flag in inputs.data_quality_flags)):
        return report
    rvol = result.get("pillars", {}).get("rvol", {})
    value = rvol.get("value")
    if (rvol.get("status") != "PASS" or type(value) not in (int, float)
            or not isfinite(value) or value <= 0):
        return report
    chart = replace(inputs, liquidity_context=replace(inputs.liquidity_context, rvol=value))
    families = ["FLAT_TOP_BREAKOUT", "CONSOLIDATION_BREAKOUT", "ASCENDING_TRIANGLE", "RANGE_BREAK"]
    for detector in build_tradeable_patterns(families):
        # The registry creates fresh instances. Never suppress global trace output.
        detector.observation_only = True
        key = detector.pattern_id
        blocked = blocking_input_reason(chart, key)
        if blocked:
            report["rejected"][key] = blocked
            continue
        pattern = detector.evaluate(chart)
        if not pattern.detected:
            report["rejected"][key] = pattern.rejection_reason
            continue
        report["detected"].append(key)
        valid, reason = validate_entry_contract(pattern)
        if not valid:
            report["rejected"][key] = reason
            continue
        trigger = _review_trigger(pattern, chart, result.get("con_id"))
        report["trigger_candidates"].append(dict(
            trigger_review=trigger,
            entry_review=_review_entry(pattern, chart, result["chart"], trigger),
            setup_id=key, trigger_type=pattern.trigger_type, trigger_level=pattern.trigger_level,
            stop_level=pattern.stop_level, invalidation_level=pattern.invalidation_level,
        ))
    report["status"] = "EVALUATED"
    return report


def _review_trigger(pattern, chart, con_id):
    """Use only the completed, distinct ten-second stream attached to this chart."""
    from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
    from src.strategies.common.triggers.trigger_registry import resolve_trigger_evaluator

    def outcome(status, reason):
        return dict(status=status, reason=reason, timeframe="10s", execution_allowed=False)

    bars = chart.timeframe_candles.get("10s")
    if not bars:
        return outcome("MISSING_EVIDENCE", "missing_10s_bars")
    if (chart.execution_refinement_timeframe != "10s"
            or chart.timeframe_provenance.get("10s") != "READ_ONLY_WATCH_COMPLETED"
            or not isinstance(bars, (list, tuple))):
        return outcome("BLOCKED", "invalid_execution_stream")
    from src.scanner.ross_watch_history import WatchTenSeconds
    if (type(con_id) is not int or con_id <= 0
            or any(type(bar) is not WatchTenSeconds or bar.symbol != chart.symbol
                   or type(bar.con_id) is not int or bar.con_id != con_id for bar in bars)
            or any(getattr(bar, "symbol", chart.symbol) != chart.symbol
                   or getattr(bar, "con_id", con_id) != con_id for bar in chart.candles)):
        return outcome("BLOCKED", "execution_identity_mismatch")
    if len(bars) != 30:
        return outcome("MISSING_EVIDENCE", "incomplete_execution_window")
    clock = chart.observed_at_utc
    invalid = abcd_candle_rejection(bars, observed_at_utc=clock, require_clock=True)
    if invalid:
        return outcome("BLOCKED", invalid)
    step = timedelta(seconds=10)
    latest = clock.replace(second=clock.second // 10 * 10, microsecond=0) - step
    if bars[-1].timestamp < latest:
        return outcome("MISSING_EVIDENCE", "latest_completed_bar_missing")
    if (bars[-1].timestamp != latest or any(b.timestamp - a.timestamp != step
                                            for a, b in zip(bars, bars[1:]))):
        return outcome("BLOCKED", "misaligned_execution_bars")
    start = chart.candles[-1].timestamp + timedelta(minutes=1)
    if latest < start or bars[0].timestamp > start:
        return outcome("MISSING_EVIDENCE", "missing_post_structure_window")
    if any(bar.timestamp >= start and bar.low <= pattern.invalidation_level for bar in bars):
        return outcome("BLOCKED", "structural_invalidation_breached")
    family = pattern.setup_family_id
    evaluator = resolve_trigger_evaluator(family)
    if evaluator is None:
        return outcome("BLOCKED", "missing_trigger_evaluator")
    payload = dict(source="canonical_pattern_result", setup_family_id=family,
                   trigger_level=pattern.trigger_level, stop_level=pattern.stop_level,
                   invalidation_level=pattern.invalidation_level, setup_metadata=pattern.setup_metadata,
                   execution_stream=dict(observation_only=True, observed_at_utc=clock.isoformat(),
                                         execution_trigger_timeframe="10s", stream_provenance="PRESENT",
                                         structure_timeframe="1m", timeframe_substitution=False))
    receipt = evaluator(payload, {"candles": list(bars)})
    reason = receipt["trigger_reason"]
    if receipt["trigger_state"] == "FIRED" and receipt["trigger_ready_now"] is True:
        return outcome("CONFIRMED", reason)
    if reason in {"execution_volume_history_missing", "execution_stream_history_missing",
                  "execution_stream_insufficient", "execution_volume_confirmation_missing"}:
        return outcome("MISSING_EVIDENCE", reason)
    return outcome("NOT_CONFIRMED" if receipt["trigger_state"] == "ARMED" else "BLOCKED", reason)


def _review_entry(pattern, chart, evidence, trigger):
    """Repeat the two-to-one watch test at the later breakout price and setup stop."""
    def blocked(reason):
        return dict(status="BLOCKED", reason=reason, execution_allowed=False)

    if trigger["status"] != "CONFIRMED":
        return blocked("TRIGGER_UNCONFIRMED")
    try:
        received = datetime.fromisoformat(evidence.get("quote_received_at_utc"))
        completed = chart.timeframe_candles["10s"][-1].timestamp + timedelta(seconds=10)
        if not completed <= received <= chart.observed_at_utc:
            return blocked("MISSING_PRICE_OR_COST")
    except (ValueError, TypeError, OverflowError):
        return blocked("MISSING_PRICE_OR_COST")
    ask = evidence.get("ask")
    cost = evidence.get("round_trip_cost")
    resistance = evidence.get("resistance")
    close = chart.timeframe_candles["10s"][-1].close
    stop = pattern.stop_level
    if (any(type(v) not in (int, float) or not 0 < v < 1e9
            for v in (ask, close, stop, pattern.trigger_level, resistance))
            or type(cost) not in (float, int) or not 0 <= cost < 1e9):
        return blocked("MISSING_PRICE_OR_COST")
    entry = max(ask, close)
    if not stop < pattern.trigger_level <= entry < resistance or ask < pattern.trigger_level:
        return blocked("INVALID_ENTRY_GEOMETRY")
    if resistance - entry - cost < 2 * (entry - stop + cost):
        return blocked("INSUFFICIENT_ROOM")
    return dict(status="SHADOW_ELIGIBLE", reason="COST_ADJUSTED_ROOM", execution_allowed=False)
