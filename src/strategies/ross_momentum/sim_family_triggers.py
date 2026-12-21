"""Dispatch registered Ross detector results to existing trigger owners in SIM."""
from dataclasses import fields
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.strategies.common.triggers.trigger_abcd_continuation import evaluate_abcd_continuation_trigger
from src.strategies.common.triggers.trigger_cup_handle import evaluate_cup_handle_trigger
from src.strategies.common.triggers.trigger_ema_pullback import evaluate_ema_pullback_trigger
from src.strategies.common.triggers.trigger_flat_top_breakout import evaluate_flat_top_breakout_trigger
from src.strategies.common.triggers.trigger_hod_break import evaluate_hod_break_trigger
from src.strategies.common.triggers.trigger_key_level_break import evaluate_key_level_break_trigger
from src.strategies.common.triggers.trigger_momentum_reclaim import evaluate_momentum_reclaim_trigger
from src.strategies.common.triggers.trigger_opening_drive import evaluate_opening_drive_trigger
from src.strategies.common.triggers.trigger_orb import evaluate_orb_trigger
from src.strategies.common.triggers.trigger_premarket_high_break import evaluate_premarket_high_break_trigger
from src.strategies.common.triggers.trigger_pullback_variants import (
    evaluate_ascending_triangle_trigger, evaluate_pennant_trigger, evaluate_range_break_trigger,
    evaluate_second_pullback_trigger, evaluate_three_bar_pullback_trigger,
)
from src.strategies.common.triggers.trigger_stair_step import evaluate_stair_step_trigger
from src.strategies.common.triggers.trigger_vwap_pullback import evaluate_vwap_pullback_trigger

ALIASES = {"GAP_CONTINUATION": "GAP_GO", "OPENING_RANGE_BREAKOUT": "ORB"}
CONTEXT = {"HALT_RESUME", "PARABOLIC_EXHAUSTION", "GAP_FILL", "OPENING_FAKEOUT", "FAILED_ORB_FAKEOUT"}
CLOSED_BAR = {"FIRST_PULLBACK", "BULL_FLAG", "CONSOLIDATION_BREAKOUT"}
TRIGGERS = {
    "ORB": evaluate_orb_trigger,
    "KEY_LEVEL_BREAK": evaluate_key_level_break_trigger,
    "ABCD": evaluate_abcd_continuation_trigger,
    "CUP_HANDLE": evaluate_cup_handle_trigger,
    "MOMENTUM_RECLAIM": evaluate_momentum_reclaim_trigger,
    "PREMARKET_HIGH_BREAK": evaluate_premarket_high_break_trigger,
    "OPENING_DRIVE": evaluate_opening_drive_trigger,
    "FLAT_TOP_BREAKOUT": evaluate_flat_top_breakout_trigger,
    "ASCENDING_TRIANGLE": evaluate_ascending_triangle_trigger,
    "PENNANT": evaluate_pennant_trigger,
    "RANGE_BREAK": evaluate_range_break_trigger,
    "HOD_BREAK": evaluate_hod_break_trigger,
    "EMA_PULLBACK": evaluate_ema_pullback_trigger,
    "VWAP_PULLBACK": evaluate_vwap_pullback_trigger,
    "THREE_BAR_PULLBACK": evaluate_three_bar_pullback_trigger,
    "TREND_CONTINUATION_STAIR_STEP": evaluate_stair_step_trigger,
    "SECOND_PULLBACK": evaluate_second_pullback_trigger,
}


def gap_stop(inputs, result, candles):
    """SIM only. Measure the first completed 10s cross against fixed NY premarket evidence."""
    from src.setup_engine.setup_families.ross_families import GapGoPattern

    ref = inputs.levels.premarket_reference
    if (not isinstance(ref, dict) or ref.get("status") != "COMPLETE_PRE"
            or result.trigger_type != "PMH_BREAK" or ref.get("high") != result.trigger_level
            or inputs.execution_refinement_timeframe != "10s" or inputs.session_label != "RTH_OPEN"):
        return None
    local = inputs.observed_at_utc.astimezone(ZoneInfo("America/New_York"))
    opening = local.replace(hour=9, minute=30, second=0, microsecond=0)
    try:
        if datetime.fromisoformat(ref["coverage_end"]) != opening:
            return None
        bars = [SimpleNamespace(start=c.timestamp, close=Decimal(str(c.close)), low=Decimal(str(c.low)))
                for c in candles if c.timestamp >= opening]
        if not bars or bars[0].start != opening:
            return None
        previous = next(c.close for c in candles if c.timestamp == opening - timedelta(seconds=10))
        status, stop, cross = GapGoPattern._offline_pmh_measurement(
            Decimal(str(result.trigger_level)), Decimal("0.01"), Decimal(str(previous)), bars)
        if status == "CROSSED" and cross == bars[-1].start + timedelta(seconds=10):
            return float(stop)
    except (ValueError, KeyError, TypeError, StopIteration, ArithmeticError):
        return None
    return None


def execution_confirmation(inputs, family, result, index, quality):
    """Use only the policy's execution stream. Never infer a trigger from detection alone."""
    tf = inputs.execution_refinement_timeframe
    candles = inputs.timeframe_candles.get(tf, ())
    if (type(index) is not int or index < 0
            or tf not in {"10s", "1m", "5m"} or len(candles) < 2
            or inputs.timeframe_provenance.get(tf) != "PRESENT"):
        return None
    # A caller can supply a detached observation without SetupMonitor.recognize().
    # Bar timestamps are starts. Require the last two completed stream buckets.
    observed = inputs.observed_at_utc
    if not isinstance(observed, datetime) or observed.utcoffset() is None:
        return None
    width = {"10s": 10, "1m": 60, "5m": 300}[tf]
    boundary = int(observed.timestamp()) // width * width
    for offset, bar in enumerate(reversed(candles[-2:]), 1):
        start = getattr(bar, "timestamp", None)
        if (not isinstance(start, datetime) or start.utcoffset() is None
                or start.timestamp() != boundary - offset * width):
            return None
    if family == "ABCD":
        # The shared trigger reports a level condition. Only its rising edge
        # is a new SIM opportunity, including after a replay restart.
        # An idle bar can carry a stale close. Both sides of the cross
        # must be traded, including when replay history is detached.
        for bar in candles[-2:]:
            volume = getattr(bar, "volume", None)
            if type(volume) not in (int, float) or not 0 < volume < float("inf"):
                return None
        level = result.trigger_level
        previous = getattr(candles[-2], "close", None)
        if (type(level) not in (int, float) or type(previous) not in (int, float)
                or not 0 < previous <= level):
            return None
    if family == "GAP_GO":
        stop = gap_stop(inputs, result, candles)
        return (candles, stop) if stop is not None else None
    if family == "PREMARKET_HIGH_BREAK" and not (result.setup_metadata or {}).get("premarket_reference"):
        return None
    stream = dict(execution_trigger_timeframe=tf, stream_provenance=inputs.timeframe_provenance[tf],
                  observed_at_utc=inputs.observed_at_utc, policy_action=quality)
    payload = {f.name: getattr(result, f.name) for f in fields(result)}
    payload.update(source="canonical_pattern_result", canonical_result_index=index,
                   ross_occurrence_authority=True, execution_stream=stream)
    prior = candles[-21:-1]
    outcome = TRIGGERS[family](payload, dict(candles=candles, rvol=inputs.liquidity_context.rvol,
                                           avg_volume=sum(c.volume for c in prior) / len(prior)))
    if outcome.get("trigger_state") == "FIRED" and outcome.get("trigger_ready_now") is True:
        return candles, result.stop_level
    return None
