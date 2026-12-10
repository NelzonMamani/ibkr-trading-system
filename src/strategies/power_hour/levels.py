"""Price-level expansion hypotheses in the exchange's actual final hour."""
from datetime import timedelta
from statistics import median

from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.range_bound_fade.session_level_fades import _prior_range
from src.strategies.support_resistance_channel.breakout import detect_breakout
from src.strategies.volatility_expansion import levels as expansion


METHODS = {
    "LATE_SESSION_EXTREME_BREAK": ("SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"),
    "LATE_DONCHIAN_BREAK": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_WIDE_RANGE_VOLUME_BREAK": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_ATR_CLEARANCE": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_BOUNDARY_PRESSURE": ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"),
    "LATE_BREAK_AND_HOLD": ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"),
    "LATE_BREAK_AND_RETEST": ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"),
    "REGULAR_OPENING_FIVE_LATE_RECLAIM": ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"),
    "PRE_POWER_HOUR_FIVE_BREAK": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"),
    "PREVIOUS_SESSION_EXTREME_BREAK": ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"),
    "POWER_HOUR_OPENING_FIVE_BREAK": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "PRE_POWER_HOUR_BALANCE_BREAK": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
}
_SHARED = {
    "LATE_SESSION_EXTREME_BREAK": "SESSION_EXTREME_EXPANSION",
    "LATE_DONCHIAN_BREAK": "DONCHIAN_TWENTY_BAR_EXPANSION",
    "LATE_WIDE_RANGE_VOLUME_BREAK": "WIDE_RANGE_VOLUME_BREAK",
    "LATE_ATR_CLEARANCE": "ATR_CLEARANCE_EXPANSION",
    "LATE_BOUNDARY_PRESSURE": "PROGRESSIVE_PRESSURE_EXPANSION",
    "LATE_BREAK_AND_HOLD": "EXPANSION_BREAK_AND_HOLD",
    "LATE_BREAK_AND_RETEST": "EXPANSION_BREAK_AND_RETEST",
}


def detect(method, side, bars, replay, assessed_at):
    if method not in METHODS or side not in ("LONG", "SHORT") or not bars:
        return None
    window = covered_regular_session_window(assessed_at)
    if window is None:
        return None
    hour = window.current_close - timedelta(hours=1)
    if not hour <= bars[-1].timestamp < assessed_at < window.current_close:
        return None
    if method in _SHARED:
        # The initiating bar for a hold/retest must also be in the final hour.
        if method in ("LATE_BREAK_AND_HOLD", "LATE_BREAK_AND_RETEST") and (
                len(bars) < 2 or bars[-2].timestamp < hour):
            return None
        return expansion.detect(_SHARED[method], side, bars, replay, assessed_at)

    if bars[0].timestamp != window.current_open:
        return None
    offset = (hour - window.current_open) // timedelta(minutes=1)
    spans = {
        "POWER_HOUR_OPENING_FIVE_BREAK": (offset, offset + 5),
        "PRE_POWER_HOUR_FIVE_BREAK": (offset - 5, offset),
        "REGULAR_OPENING_FIVE_LATE_RECLAIM": (0, 5),
        "PRE_POWER_HOUR_BALANCE_BREAK": (offset - 60, offset),
        "PREVIOUS_SESSION_EXTREME_BREAK": (len(bars)-1-replay.baseline_bars, len(bars)-1),
    }
    start, end = spans[method]
    if start < 0 or len(bars) <= end:
        return None
    formation = bars[start:end]
    lo, hi = min(b.low for b in formation), max(b.high for b in formation)
    sign = 1 if side == "LONG" else -1
    if method == "PREVIOUS_SESSION_EXTREME_BREAK":
        pair = _prior_range(replay, window, 1, side)
        if pair is None:
            return None
        lo, hi = pair
    rail = hi if sign == 1 else -lo
    if method in ("REGULAR_OPENING_FIVE_LATE_RECLAIM", "PRE_POWER_HOUR_FIVE_BREAK"):
        disqualified = sign*bars[-2].close > rail or sign*bars[-1].open > rail
    else:
        since = 0 if method == "PREVIOUS_SESSION_EXTREME_BREAK" else end
        disqualified = any(sign*b.close > rail for b in bars[since:-1])
    if disqualified:
        return None
    last = bars[-1]
    if (last.range <= 1.25 * median(b.range for b in formation)
            or last.volume < 1.25 * median(b.volume for b in formation)):
        return None
    levels = detect_breakout("DIRECT_CHANNEL_BREAK", side, [*formation, last], [(lo, hi)]*(len(formation)+1))
    if levels is None:
        return None
    target = levels[2]
    if sign*(last.high if sign == 1 else last.low) >= sign*target:
        return None
    return levels
