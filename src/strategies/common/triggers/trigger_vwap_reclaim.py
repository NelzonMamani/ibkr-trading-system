"""Evaluate a measured P06 reclaim using completed bars from the reviewed open."""

from datetime import datetime, timedelta

from src.core.engines.level_engine import LevelEngine
from src.market_data.session_pct_change import covered_opening_window
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


_MINUTE = timedelta(minutes=1)


def _result(reason, *, state="BLOCKED", vwap=None, stop=None):
    return {
        "trigger_type": "XL_VWAP_RECLAIM",
        "trigger_state": state,
        "trigger_ready_now": state == "FIRED",
        "trigger_reason": reason,
        "trigger_price_reference": vwap,
        "invalidation_price_reference": stop,
    }


def evaluate_vwap_reclaim_trigger(setup, inputs):
    stream = setup.get("execution_stream")
    if (
        setup.get("source") != "measured_vwap_replay"
        or not isinstance(stream, dict)
        or stream.get("stream_provenance") != "PRESENT"
        or stream.get("execution_trigger_timeframe") != "1m"
    ):
        return _result("vwap_reclaim_requires_measured_minute_stream")
    try:
        observed_at = datetime.fromisoformat(stream.get("observed_at_utc"))
    except (TypeError, ValueError):
        return _result("vwap_reclaim_observation_time_invalid")
    window = covered_opening_window(observed_at)
    if window is None or window.phase != "RTH_OPEN":
        return _result("vwap_reclaim_reviewed_open_missing")

    bars = inputs.get("candles") or []
    if len(bars) < 3 or any(not isinstance(bar, Candle) for bar in bars):
        return _result("vwap_reclaim_opening_bars_missing")
    if any(not isinstance(bar.timestamp, datetime) or bar.timestamp.utcoffset() is None for bar in bars):
        return _result("vwap_reclaim_invalid_candle_timestamps")
    rejection = abcd_candle_rejection(bars, observed_at_utc=observed_at, require_clock=True)
    if rejection:
        return _result("vwap_reclaim_" + rejection.lower())
    if any(bar.timestamp != window.current_open + index * _MINUTE for index, bar in enumerate(bars)):
        return _result("vwap_reclaim_opening_anchor_incomplete")
    reclaim_end = bars[-1].timestamp + _MINUTE
    if not reclaim_end <= observed_at < reclaim_end + _MINUTE:
        return _result("vwap_reclaim_latest_completed_minute_required")

    prior_bars = bars[:-1]
    vwap = LevelEngine().compute_levels(
        symbol=setup.get("symbol") or "",
        candles=prior_bars,
        intraday_data={"session": "RTH"},
        premarket_data={},
    )["vwap"]
    flush, reclaim = bars[-2:]
    if vwap is None or vwap <= 0 or any(bar.volume <= 0 for bar in prior_bars):
        return _result("vwap_reclaim_measured_vwap_missing")
    supplied_anchor = setup.get("trigger_level")
    if supplied_anchor is not None and (type(supplied_anchor) not in (int, float) or supplied_anchor != vwap):
        return _result("vwap_reclaim_anchor_mismatch")
    if any(type(setup.get(key)) not in (int, float) or setup[key] != flush.low
           for key in ("stop_level", "invalidation_level")):
        return _result("vwap_reclaim_flush_low_mismatch")

    detected = detect_setup_family("SF_VWAP_RECLAIM", SetupContext(
        candles=(flush, reclaim), indicators={"vwap": vwap},
    )).detected
    if not detected:
        return _result("vwap_reclaim_close_cross_missing", state="ARMED", vwap=vwap, stop=flush.low)
    if reclaim.low <= flush.low or reclaim.volume <= sum(bar.volume / len(prior_bars) for bar in prior_bars):
        return _result("vwap_reclaim_participation_or_flush_hold_missing", state="ARMED", vwap=vwap, stop=flush.low)
    return _result("vwap_reclaim_close_cross_confirmed", state="FIRED", vwap=vwap, stop=flush.low)
