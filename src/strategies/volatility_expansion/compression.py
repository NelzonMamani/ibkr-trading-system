"""Intraday compression hypotheses measured before a decisive, expanding close."""

from math import isfinite
from statistics import median

from src.strategies.common.candles.multi_candle import detect_inside_bar
from src.strategies.common.intraday_replay import (
    bound_adjusted_replay_daily_history, covered_regular_session_window, covered_replay_close_sessions,
)
from src.strategies.volatility_contraction_breakout.bands import measure_squeeze


METHODS = {
    key: (family, "XL_RANGE_BREAK") for family, keys in (
        ("SF_COMPRESSION_COIL", ("NR4_RELEASE", "NR7_RELEASE", "INSIDE_BAR_RELEASE",
                                 "INSIDE_NR4_RELEASE", "INSIDE_NR7_RELEASE",
                                 "NESTED_INSIDE_RELEASE", "PROGRESSIVE_COIL_RELEASE")),
        ("SF_VOLATILITY_SQUEEZE", ("BANDWIDTH_LOW_RELEASE", "BB_KELTNER_RELEASE",
                                   "TRUE_RANGE_COMPRESSION_RELEASE")),
    ) for key in keys
}


DAILY_LOOKBACKS = {
    "DAILY_NR4_RELEASE": 4, "DAILY_NR7_RELEASE": 7, "DAILY_INSIDE_RELEASE": 2,
    "DAILY_INSIDE_NR4_RELEASE": 4, "DAILY_INSIDE_NR7_RELEASE": 7,
}
METHODS.update({name: ("SF_COMPRESSION_COIL", "XL_RANGE_BREAK") for name in DAILY_LOOKBACKS})


def _next_session_break(method, side, bars, replay, assessed_at):
    window = covered_regular_session_window(assessed_at)
    daily = replay.previous_history
    if window is None or daily is None:
        return None
    receipt = bound_adjusted_replay_daily_history(daily, row=replay.candidate, assessed_at=window.current_open)
    lookback = DAILY_LOOKBACKS[method]
    if (receipt is None or len(daily) < lookback or receipt[0] < window.previous_close
            or daily.request_id == replay.history.request_id or daily.contract_identity != replay.history.contract_identity
            or daily[-1].timestamp != window.previous_close):
        return None
    days = daily[-lookback:]
    if (not covered_replay_close_sessions(tuple(d.timestamp for d in days))
            or any(d.range <= 0 or d.volume <= 0 for d in days)):
        return None
    setup, mother = days[-1], days[-2]
    if "NR" in method and any(setup.range >= d.range for d in days[:-1]):
        return None
    if "INSIDE" in method and not mother.low < setup.low < setup.high < mother.high:
        return None
    before, last = bars[:-1], bars[-1]
    if last.range <= median(b.range for b in before) or last.volume < 1.25 * median(b.volume for b in before):
        return None
    high, low = setup.high, setup.low
    projected = median(d.range for d in days[:-1])
    if side == "LONG":
        target = high + projected
        if min(b.low for b in bars) > low and max(b.high for b in before) <= high and last.open <= high < last.close and last.high < target:
            return high, low, target
    else:
        target = low - projected
        if max(b.high for b in bars) < high and min(b.low for b in before) >= low and last.open >= low > last.close and last.low > target > 0:
            return low, high, target
    return None


def detect(method, side, bars, replay, assessed_at):
    if method not in METHODS or side not in ("LONG", "SHORT") or len(bars) < 5:
        return None
    prior, trigger_bar = bars[:-1], bars[-1]
    if any(not all(type(v) in (float, int) and isfinite(v) and v > 0
                   for v in (b.open, b.high, b.low, b.close, b.volume))
           or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
           for b in bars):
        return None
    if method in DAILY_LOOKBACKS:
        return _next_session_break(method, side, bars, replay, assessed_at)
    reference = prior[-20:]
    if (trigger_bar.range <= median(b.range for b in reference)
            or trigger_bar.volume < 1.25 * median(b.volume for b in reference)):
        return None
    long = side == "LONG"
    if method in {"BB_KELTNER_RELEASE", "BANDWIDTH_LOW_RELEASE"}:
        variant = "KELTNER" if method == "BB_KELTNER_RELEASE" else "BANDWIDTH"
        result = measure_squeeze(bars, variant, 20, 20, side=side)
        if result is None:
            return None
        lower, upper = result["pre_break_lower_band"], result["pre_break_upper_band"]
        # Flat closes can give a zero-width band: require the actual range to break.
        lower = min(lower, prior[-1].low)
        upper = max(upper, prior[-1].high)
    else:
        shape = _compressed_structure(method, prior)
        if not shape:
            return None
        lower = min(b.low for b in shape)
        upper = max(b.high for b in shape)
    if upper <= lower:
        return None
    trigger, stop = (upper, lower) if long else (lower, upper)
    # A range extension projects the larger of the structure width or the
    # pre-release trading span. The projection is fixed before the entry bar.
    projection = max(upper-lower, max(b.high for b in reference)-min(b.low for b in reference))
    target = trigger + projection if long else trigger - projection
    if long:
        passed = stop < trigger_bar.low and max(trigger_bar.open, trigger) < trigger_bar.close and trigger_bar.high < target
    else:
        passed = stop > trigger_bar.high and min(trigger_bar.open, trigger) > trigger_bar.close and trigger_bar.low > target
    return (trigger, stop, target) if passed and target > 0 else None


def _compressed_structure(method, prior):
    if "NR4" in method or "NR7" in method:
        period = 4 if "NR4" in method else 7
        if len(prior) < period or prior[-1].range >= min(b.range for b in prior[-period:-1]):
            return None
    if method.startswith("INSIDE") or method == "NESTED_INSIDE_RELEASE":
        nested = method == "NESTED_INSIDE_RELEASE"
        legs = prior[-3:] if nested else prior[-2:]
        if any(not detect_inside_bar([a, b]) or b.range >= a.range for a, b in zip(legs, legs[1:])):
            return None
        return legs  # Outside the enclosing mother bar, rather than its inside high/low.
    if method.startswith("NR"):
        return prior[-1:]
    if method == "TRUE_RANGE_COMPRESSION_RELEASE":
        if len(prior) < 12:
            return None
        tr = [max(b.high,a.close)-min(b.low,a.close) for a,b in zip(prior[-12:],prior[-11:])]
        if median(tr[:-3]) <= 0 or max(tr[-3:]) >= 0.6*median(tr[:-3]):
            return None
        return prior[-3:]
    if method == "PROGRESSIVE_COIL_RELEASE" and len(prior) >= 9:
        boxes = [prior[-9:][i:i+3] for i in (0, 3, 6)]
        tops = [max(b.high for b in box) for box in boxes]
        lows = [min(b.low for b in box) for box in boxes]
        if tops[0] > tops[1] > tops[2] and lows[0] < lows[1] < lows[2]:
            return boxes[-1]
    return None
