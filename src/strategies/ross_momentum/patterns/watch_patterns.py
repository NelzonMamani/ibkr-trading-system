"""Measure watch-only breakout candidates without runtime dispatch or order authority."""
from dataclasses import replace
from datetime import datetime, timedelta
from math import isfinite

from .pattern_inputs import PatternInputs
from .setup_fidelity import blocking_input_reason


def review_watch_patterns(result, inputs):
    """Report entry-contract eligibility only. No trigger evaluation or intent creation."""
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
        report["trigger_candidates"].append(dict(
            setup_id=key, trigger_type=pattern.trigger_type, trigger_level=pattern.trigger_level,
            stop_level=pattern.stop_level, invalidation_level=pattern.invalidation_level,
        ))
    report["status"] = "EVALUATED"
    return report
