"""Price entries against channel rails frozen before the first setup bar.

Geometric projections are evaluated at each bar, including the retest bar.
Range, pressure, slope and participation thresholds are replay assumptions.
"""
from math import isfinite
from statistics import median

# Number of bars following the frozen formation.
BREAKOUT_METHODS = {
    "DIRECT_CHANNEL_BREAK": 1,
    "ABC_MEASURED_MOVE_CONTINUATION": 4,
    "EXPANDING_RANGE_BREAK": 1,
    "BOUNDARY_PRESSURE_BREAK": 4,
    "BREAK_AND_HOLD": 2,
    "INTRADAY_BREAKAWAY_GAP_HOLD": 2,
    "BREAKOUT_RETEST": 2,
    "TREND_CHANNEL_ACCELERATION": 1,
    "COUNTERTREND_CHANNEL_BREAK": 1,
}


def _real(value):
    return type(value) in (float, int) and isfinite(value)


def detect_breakout(method, side, bars, bounds):
    """Return executable boundary, structural stop and channel projection.

    Caller supplies completed chronological bars and aligned frozen bounds.
    Price comparisons are oriented toward the breakout, so short trades use
    the exact mirror of long trades. The entry caller verifies the bid/ask.
    """
    if method not in BREAKOUT_METHODS or side not in ("LONG", "SHORT"):
        return None
    if len(bars) != len(bounds):
        return None
    start = len(bars) - BREAKOUT_METHODS[method]
    if start < 3:
        return None
    for bar, pair in zip(bars, bounds):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        lo, hi = pair
        if not all(_real(x) for x in (lo, hi, bar.open, bar.high, bar.low, bar.close, bar.volume)):
            return None
        if not (0 < lo < hi and 0 < bar.low <= min(bar.open, bar.close)
                <= max(bar.open, bar.close) <= bar.high and bar.volume > 0):
            return None

    sign = 1 if side == "LONG" else -1
    rail = [hi if sign == 1 else -lo for lo, hi in bounds]
    widths = [hi - lo for lo, hi in bounds]
    closes = [sign * b.close for b in bars]
    if not rail[start-1] - widths[start-1] <= closes[start-1] <= rail[start-1]:
        return None
    extreme_in = [b.low if sign == 1 else -b.high for b in bars]
    extreme_out = [b.high if sign == 1 else -b.low for b in bars]
    breakout = len(bars) - (2 if method in ("BREAK_AND_HOLD", "BREAKOUT_RETEST", "INTRADAY_BREAKAWAY_GAP_HOLD") else 1)
    if closes[breakout] <= max(rail[breakout], sign * bars[breakout].open):
        return None

    if method == "ABC_MEASURED_MOVE_CONTINUATION":
        # A is a completed pivot inside the channel. The drive to B tests the
        # rail, then C retraces part of AB. Enter only on a later close above
        # both B and the rail, provided this bar has not also broken C.
        a, b, c, last = range(start, start + 4)
        origin, peak, retracement = extreme_in[a], extreme_out[b], extreme_in[c]
        leg = peak - origin
        if not (origin < min(extreme_in[a-1], extreme_in[b])
                and peak > max(extreme_out[a], extreme_out[c])
                and closes[b] > max(extreme_out[a], sign * bars[b].open)
                and abs(peak - rail[b]) <= 0.10 * widths[b]
                and closes[c] < min(closes[b], sign * bars[c].open)):
            return None
        if not (leg > 0 and 0.25 * leg <= peak - retracement <= 0.67 * leg
                and extreme_in[last] > retracement and closes[last] > peak):
            return None
        trigger = max(rail[last], peak)
        target = retracement + leg
        if closes[last] >= target or min(sign * target, sign * retracement) <= 0:
            return None
        return sign * trigger, sign * retracement, sign * target

    if method == "EXPANDING_RANGE_BREAK":
        typical_range = median(b.high - b.low for b in bars[:start])
        typical_volume = median(b.volume for b in bars[:start])
        b = bars[breakout]
        if b.high - b.low < 1.5 * typical_range or b.volume < 1.5 * typical_volume:
            return None
    elif method == "BOUNDARY_PRESSURE_BREAK":
        # A series of higher lows below resistance (lower highs above support)
        # tests the rail repeatedly while the opposing swing loses distance.
        prior = range(start, breakout)
        distances = [rail[i] - extreme_in[i] for i in prior]
        if not distances[0] > distances[1] > distances[2] > 0:
            return None
        for i in prior:
            tolerance = 0.1 * widths[i]
            if (not rail[i] - tolerance <= extreme_out[i] <= rail[i] + tolerance
                    or closes[i] > rail[i] or extreme_in[i] < rail[i] - widths[i]):
                return None
    elif method in ("TREND_CHANNEL_ACCELERATION", "COUNTERTREND_CHANNEL_BREAK"):
        drift = rail[start-1] - rail[0]
        if method == "COUNTERTREND_CHANNEL_BREAK":
            drift = -drift
        if drift < 0.15 * median(widths[:start]):
            return None

    last = len(bars) - 1
    trigger = rail[last]
    stop = extreme_in[last]
    if method == "BREAKOUT_RETEST":
        tolerance = 0.10 * widths[last]
        if not (rail[last] - tolerance <= stop <= rail[last] + tolerance
                and closes[last] > max(rail[last], sign * bars[last].open)
                and closes[last] > stop):
            return None
        trigger = max(rail[last], sign * bars[last].open)
    elif method in ("BREAK_AND_HOLD", "INTRADAY_BREAKAWAY_GAP_HOLD"):
        if method == "INTRADAY_BREAKAWAY_GAP_HOLD":
            flatness = max(rail[:start]) - min(rail[:start])
            if (flatness > .10 * median(widths[:start])
                    or extreme_in[breakout] <= max(rail[breakout], extreme_out[breakout-1])
                    or bars[breakout].volume < 1.5 * median(b.volume for b in bars[:start])):
                return None
        if extreme_in[last] <= rail[last] or closes[last] <= extreme_out[breakout]:
            return None
        trigger = max(rail[last], extreme_out[breakout])
        stop = rail[last]
    else:
        stop = min(stop, rail[last])
    target = rail[last] + widths[last]
    if not stop < closes[last] < target or min(sign * stop, sign * target) <= 0:
        return None
    return sign * trigger, sign * stop, sign * target
