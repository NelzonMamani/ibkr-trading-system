"""Final-hour resumption of a prior move, with a completed pullback and executable trigger."""
from datetime import timedelta
from statistics import median

from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.volatility_expansion import compression, flags, impulse


METHODS = {
    "LATE_FAILED_OPPOSITE_EDGE_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "MIDDAY_SQUEEZE_POWER_HOUR_RELEASE": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_FIRST_PULLBACK": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_PARALLEL_FLAG": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_TIGHT_SHELF": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_CONVERGING_PENNANT": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "LATE_MEASURED_SECOND_LEG": ("SF_POWER_HOUR_EXPANSION", "XL_MEASURED_MOVE"),
    "LATE_SESSION_VWAP_RECOVERY": ("SF_KEY_LEVEL_BREAK", "XL_VWAP_RECLAIM"),
}

_FLAG_TYPES = {
    "LATE_TIGHT_SHELF": "TIGHT_SHELF_FLAG_BREAK",
    "LATE_CONVERGING_PENNANT": "CONTRACTING_PENNANT_BREAK",
    "LATE_MEASURED_SECOND_LEG": "FLAG_MEASURED_SECOND_LEG",
}


def detect(method, side, bars, replay, assessed_at):
    if method not in METHODS or side not in ("LONG", "SHORT"):
        return None
    if method == "LATE_FAILED_OPPOSITE_EDGE_EXPANSION":
        return impulse.detect("FAILED_OPPOSITE_BREAK_EXPANSION", side, bars, replay, assessed_at)
    if method == "MIDDAY_SQUEEZE_POWER_HOUR_RELEASE":
        window = covered_regular_session_window(assessed_at)
        if window is None or not bars:
            return None
        hour_start = window.current_close - timedelta(hours=1)
        pre_hour = [bar for bar in bars if bar.timestamp < hour_start]
        if len(pre_hour) < 40 or bars[-1].timestamp < hour_start:
            return None
        base = pre_hour[-20:]
        earlier = pre_hour[-40:-20]
        if median(b.range for b in base) >= .7 * median(b.range for b in earlier):
            return None
        upper, lower = max(b.high for b in base), min(b.low for b in base)
        if any(not lower <= b.close <= upper for b in bars[len(pre_hour):-1]):
            return None
        levels = compression.detect("BB_KELTNER_RELEASE", side, bars, replay, assessed_at)
        if levels is None:
            return None
        trigger, stop, target = levels
        if side == "LONG" and bars[-1].close > upper:
            return max(trigger, upper), stop, target
        if side == "SHORT" and bars[-1].close < lower:
            return min(trigger, lower), stop, target
        return None
    if method == "LATE_PARALLEL_FLAG" or method in _FLAG_TYPES:
        underlying = ("BULL_FLAG_BREAK" if side == "LONG" else "BEAR_FLAG_BREAK"
                      ) if method == "LATE_PARALLEL_FLAG" else _FLAG_TYPES[method]
        return flags.detect(underlying, side, bars, replay, assessed_at)

    n = replay.baseline_bars
    if type(n) is not int or n < 4 or len(bars) < n + 4:
        return None
    sign = 1 if side == "LONG" else -1
    def high(b):
        return b.high if sign == 1 else -b.low
    def low(b):
        return b.low if sign == 1 else -b.high

    ref = bars[-n-4:-4]
    first, second, pause, last = bars[-4:]
    typical = median(b.high-b.low for b in ref)
    normal_volume = median(b.volume for b in ref)
    if typical <= 0 or normal_volume <= 0 or last.volume < 1.25 * normal_volume:
        return None
    if method == "LATE_FIRST_PULLBACK":
        base_high = max(high(b) for b in ref)
        if not (sign*first.close > max(base_high, sign*first.open)
                and sign*second.close > max(high(first), sign*second.open)
                and min(first.volume, second.volume) >= normal_volume):
            return None
        height = high(second) - low(first)
        stop, trigger = low(pause), high(pause)
        if not (height >= 2*typical and low(second) <= stop < sign*second.close
                and stop >= high(second) - .5*height
                and sign*pause.close < sign*pause.open and trigger <= high(second)
                and pause.volume < min(first.volume, second.volume)):
            return None
        target = stop + height
    else:
        # Running session VWAP uses only bars available at each respective close.
        price_volume = sum((b.high+b.low+b.close)/3*b.volume for b in bars[:-2])
        volume = sum(b.volume for b in bars[:-2])
        if volume <= 0 or pause.volume <= 0:
            return None
        previous = sign*price_volume/volume
        price_volume += (pause.high+pause.low+pause.close)/3*pause.volume
        volume += pause.volume
        dipped = sign*price_volume/volume
        price_volume += (last.high+last.low+last.close)/3*last.volume
        crossed = sign*price_volume/(volume+last.volume)
        if not (sign*second.close > previous and sign*pause.close < dipped
                and sign*last.close > crossed):
            return None
        trigger = max(crossed, high(pause))
        stop = low(pause)
        target = max(high(b) for b in bars[:-2])
    if not (sign*last.close > max(trigger, sign*last.open) and low(last) > stop
            and high(last) < target and min(sign*trigger, sign*stop, sign*target)>0):
        return None
    return sign*trigger, sign*stop, sign*target
