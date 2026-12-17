"""Long continuation rules evaluated on completed bars of a single interval.

Numeric tolerances are operational definitions for simulation. The caller binds
bars to their contract, exchange schedule, interval and point-in-time source.
"""
from math import isfinite


METHODS = frozenset({
    "HIGHER_HIGH_HIGHER_LOW", "BREAKOUT_RETEST", "ORDERLY_PULLBACK_BREAK",
    "RISING_TRENDLINE_BOUNCE", "FLAG_CONTINUATION", "PENNANT_CONTINUATION",
    "RECTANGLE_CONTINUATION", "ASCENDING_TRIANGLE_CONTINUATION",
})


def _pivots(bars, side):
    # A pivot needs a completed bar on either side. An outside bar can be
    # ambiguous and is excluded to avoid assuming an intrabar high/low order.
    result = []
    for i in range(1, len(bars) - 1):
        a, b, c = bars[i-1:i+2]
        high = b.high > max(a.high, c.high)
        low = b.low < min(a.low, c.low)
        if high != low and (high if side == "H" else low):
            result.append((i, b.high if high else b.low))
    return result


def _swing_break(prior, current):
    highs, lows = _pivots(prior, "H"), _pivots(prior, "L")
    if len(highs) < 2 or len(lows) < 2:
        return False
    h1, h2 = highs[-2:]
    l1, l2 = lows[-2:]
    return (h1[0] < l1[0] < h2[0] < l2[0] and h2[1] > h1[1] and l2[1] > l1[1]
            and max(b.high for b in prior[h2[0]+1:]) <= h2[1] < current.close)


def _line_bounce(prior, current):
    lows = _pivots(prior, "L")
    if len(lows) < 2:
        return False
    (i, first), (j, second) = lows[-2:]
    if second <= first or j - i < 2:
        return False
    slope = (second-first) / (j-i)
    # A line already broken on a prior close cannot signal a fresh hold.
    if any(b.close < second + slope*(k-j) for k, b in enumerate(prior) if k > j):
        return False
    line = second + slope*(len(prior)-j)
    return current.low <= line < current.close and current.close > prior[-1].high


def _pattern(method, bars):
    # Four impulse bars followed by five consolidation bars and a trigger bar.
    pole, base, current = bars[-10:-6], bars[-6:-1], bars[-1]
    height = pole[-1].close - pole[0].open
    if height <= 0 or any(b.close <= a.close for a, b in zip(pole, pole[1:])):
        return False
    top, bottom = max(b.high for b in base), min(b.low for b in base)
    if top-bottom > height/2 or bottom < pole[-1].close-height/2 or current.close <= top:
        return False
    highs, lows = [b.high for b in base], [b.low for b in base]
    falling_highs = all(y < x for x, y in zip(highs, highs[1:]))
    rising_lows = all(y > x for x, y in zip(lows, lows[1:]))
    if method == "FLAG_CONTINUATION":
        falling_lows = all(y < x for x, y in zip(lows, lows[1:]))
        return falling_highs and falling_lows and abs((highs[0]-highs[-1])-(lows[0]-lows[-1])) <= height*.1
    if method == "PENNANT_CONTINUATION":
        return falling_highs and rising_lows
    tolerance = height*.04
    level_highs = max(highs)-min(highs) <= tolerance
    if method == "ASCENDING_TRIANGLE_CONTINUATION":
        return level_highs and rising_lows and lows[-1]-lows[0] > tolerance
    # Require two separate resistance and support tests on a genuine width.
    return (top-bottom > 2*tolerance and level_highs and max(lows)-min(lows) <= tolerance
            and min(highs) > max(lows))


def detect(method, bars):
    """Return whether the latest completed close triggers a fresh long setup."""
    if method not in METHODS or not bars or len(bars) < 10:
        return False
    # Bound pivot history so observations outside the declared window cannot
    # silently change a pivot setup; other methods have shorter fixed windows.
    bars = bars[-40:]
    for b in bars:
        prices = (b.open, b.high, b.low, b.close)
        try:
            if any(type(p) not in (int, float) or not isfinite(p) or p <= 0 for p in prices):
                return False
        except OverflowError:
            return False
        if b.low > min(b.open, b.close) or b.high < max(b.open, b.close):
            return False
    prior, current = bars[:-1], bars[-1]
    if method == "HIGHER_HIGH_HIGHER_LOW":
        return _swing_break(prior, current)
    if method == "RISING_TRENDLINE_BOUNCE":
        return _line_bounce(prior, current)
    if method == "BREAKOUT_RETEST":
        # Five bars establish resistance, followed by a breakout, two holding
        # bars, then a close above both retest highs.
        level = max(b.high for b in bars[-9:-4])
        breakout, a, b = bars[-4:-1]
        return (breakout.close > level and min(a.low, b.low) <= level and
                min(a.close, b.close) >= level and current.close > max(a.high, b.high))
    if method == "ORDERLY_PULLBACK_BREAK":
        leg, pullback = bars[-8:-4], bars[-4:-1]
        advance = leg[-1].close-leg[0].close
        return (all(b.close > a.close for a, b in zip(leg, leg[1:])) and
                all(b.high < a.high and b.close < a.close for a, b in zip([leg[-1], *pullback], pullback)) and
                min(b.low for b in pullback) > leg[-1].close-advance/2 and
                current.close > pullback[-1].high)
    return _pattern(method, bars)
