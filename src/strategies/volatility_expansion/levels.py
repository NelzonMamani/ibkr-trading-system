"""Intraday price-level expansion methods, using completed pre-break evidence."""
from math import isfinite
from statistics import median

from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.support_resistance_channel.breakout import detect_breakout


METHODS = {
    "OPENING_FIVE_MINUTE_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "INITIAL_BALANCE_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "SESSION_EXTREME_EXPANSION": ("SF_RANGE_EXPANSION", "XL_HOD_BREAK"),
    "DONCHIAN_TWENTY_BAR_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "KELTNER_OUTER_BAND_EXPANSION": ("SF_VOLATILITY_EXPANSION", "XL_RANGE_BREAK"),
    "ATR_CLEARANCE_EXPANSION": ("SF_VOLATILITY_EXPANSION", "XL_RANGE_BREAK"),
    "WIDE_RANGE_VOLUME_BREAK": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "PROGRESSIVE_PRESSURE_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "EXPANSION_BREAK_AND_HOLD": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "EXPANSION_BREAK_AND_RETEST": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
}

_STRUCTURE = {
    "PROGRESSIVE_PRESSURE_EXPANSION": ("BOUNDARY_PRESSURE_BREAK", 4),
    "EXPANSION_BREAK_AND_HOLD": ("BREAK_AND_HOLD", 2),
    "EXPANSION_BREAK_AND_RETEST": ("BREAKOUT_RETEST", 2),
}


def _keltner_band(history, direction):
    """Prior-bar EMA20 plus/minus two times Wilder ATR10; SMA-seeded."""
    if len(history) < 20:
        return None
    ema = sum(b.close for b in history[:20]) / 20
    for bar in history[20:]:
        ema += (2 / 21) * (bar.close - ema)
    previous = history[0].open
    ranges = []
    for bar in history:
        ranges.append(max(previous, bar.high) - min(previous, bar.low))
        previous = bar.close
    atr = sum(ranges[:10])/10
    for value in ranges[10:]:
        atr += (value - atr)/10
    return direction * ema + 2 * atr


def detect(method, side, bars, replay, assessed_at):
    if method not in METHODS or side not in ("LONG", "SHORT"):
        return None
    structure, count = _STRUCTURE.get(method, ("DIRECT_CHANNEL_BREAK", 1))
    start = len(bars) - count
    lookback = replay.baseline_bars
    if type(lookback) is not int or lookback < 3 or start < lookback:
        return None
    form = bars[start-lookback:start]
    if method in ("OPENING_FIVE_MINUTE_EXPANSION", "INITIAL_BALANCE_EXPANSION",
                  "SESSION_EXTREME_EXPANSION"):
        window = covered_regular_session_window(assessed_at)
        opening_length = {"OPENING_FIVE_MINUTE_EXPANSION": 5, "INITIAL_BALANCE_EXPANSION": 60}.get(method, start)
        if window is None or bars[0].timestamp != window.current_open or start < opening_length:
            return None
        form = bars[:opening_length]
    elif method == "DONCHIAN_TWENTY_BAR_EXPANSION":
        if start < 20:
            return None
        form = bars[start-20:start]

    lo, hi = min(b.low for b in form), max(b.high for b in form)
    if not (isfinite(lo) and isfinite(hi) and 0 < lo < hi):
        return None
    direction = 1 if side == "LONG" else -1
    rail = hi if direction == 1 else -lo
    if method in ("OPENING_FIVE_MINUTE_EXPANSION", "INITIAL_BALANCE_EXPANSION"):
        # First accepted directional expansion out of the frozen opening range.
        if any(direction*b.close > rail for b in bars[len(form):start]):
            return None

    history = bars[:start]
    prior = history[-lookback:]
    # Include the previous close in true range for each bar; the first available
    # minute uses its own opening price when no earlier trade bar exists.
    previous = history[-lookback-1].close if len(history) > lookback else prior[0].open
    ranges = []
    for bar in prior:
        ranges.append(max(previous, bar.high) - min(previous, bar.low))
        previous = bar.close
    typical = median(ranges)
    volume = median(b.volume for b in prior)
    break_index = len(bars) - 2 if count == 2 else len(bars)-1
    impulse = bars[break_index]
    impulse_range = max(bars[break_index-1].close, impulse.high) - min(bars[break_index-1].close, impulse.low)
    if (typical <= 0 or volume <= 0 or impulse_range < 1.25 * typical or impulse.volume < 1.25 * volume
            or direction*(impulse.close-impulse.open) <= 0):
        return None
    if method == "WIDE_RANGE_VOLUME_BREAK" and (impulse.high-impulse.low < 1.5*typical or impulse.volume < 1.5*volume):
        return None
    threshold = rail
    if method == "ATR_CLEARANCE_EXPANSION":
        # Arithmetic average true range over the configured completed formation.
        threshold += .5 * sum(ranges)/len(ranges)
        if direction * impulse.close <= threshold:
            return None
    if method == "KELTNER_OUTER_BAND_EXPANSION":
        band = _keltner_band(history, direction)
        if band is None or direction*history[-1].close > band:
            return None
        threshold = max(threshold, band)
        if direction*impulse.close <= threshold:
            return None
    clipped = [*form, *bars[start:]]
    levels = detect_breakout(structure, side, clipped, [(lo, hi)] * len(clipped))
    if levels is None:
        return None
    trigger, stop, target = levels
    if (side == "LONG" and bars[-1].high >= target) or (side == "SHORT" and bars[-1].low <= target):
        return None
    return direction * max(direction * trigger, threshold), stop, target
