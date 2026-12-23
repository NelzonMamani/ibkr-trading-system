"""Classic OHLC trend entries on finalized homogeneous bars, without look-ahead.

The caller supplies point-in-time contract and session validation. These are
daily-close adaptations except for Turtle channel penetration and SAR flips.
"""

from dataclasses import dataclass
from math import isfinite
from statistics import fmean, pstdev

METHODS = frozenset({
    "DONCHIAN_20", "DONCHIAN_55", "DONCHIAN_252", "TURTLE_S1_20", "TURTLE_S1_FAILSAFE_55",
    "TURTLE_S2_55", "BOLLINGER_BREAKOUT", "KELTNER_BREAKOUT",
    "ATR_BAND_BREAKOUT", "SUPERTREND_FLIP", "PARABOLIC_SAR_FLIP",
})


@dataclass(frozen=True)
class BreakoutSignal:
    variant: str
    direction: str
    trigger_level: float
    stop_level: float


def _signal(method, side, level, stop):
    if min(level, stop) <= 0 or not isfinite(level) or not isfinite(stop):
        return None
    if (level - stop) * side <= 0:
        return None
    return BreakoutSignal(method, "LONG" if side == 1 else "SHORT", level, stop)


def _smoothed(values, period, alpha):
    levels = [None] * (period - 1)
    if len(values) < period:
        return levels[:len(values)]
    value = fmean(values[:period])
    levels.append(value)
    for observation in values[period:]:
        value += alpha * (observation - value)
        levels.append(value)
    return levels


def _atr(bars, period):
    ranges = [bars[0].high - bars[0].low]
    for previous, bar in zip(bars, bars[1:]):
        ranges.append(max(bar.high, previous.close) - min(bar.low, previous.close))
    return _smoothed(ranges, period, 1 / period)


def _channel(bars, i, period):
    past = bars[i-period:i]
    return max(b.high for b in past), min(b.low for b in past)


def _band_breakout(method, bars):
    closes = [b.close for b in bars]
    if method.startswith("DONCHIAN"):
        period = int(method.split("_")[1])
    else:
        period = 20
    if len(bars) < period + 2:
        return None
    ema = _smoothed(closes, 20, 2 / 21)
    atr = _atr(bars, 10)
    bounds = []
    for i in (len(bars)-2, len(bars)-1):
        window = closes[i-period:i]
        if method.startswith("DONCHIAN"):
            bounds.append(_channel(bars, i, period))
        elif method == "BOLLINGER_BREAKOUT":
            mid, width = fmean(window), 2 * pstdev(window)
            bounds.append((mid + width, mid - width))
        else:
            mid = ema[i-1] if method == "KELTNER_BREAKOUT" else closes[i-1]
            width = 2 * atr[i-1]
            bounds.append((mid + width, mid - width))
    (old_up, old_down), (up, down) = bounds
    if closes[-2] <= old_up and closes[-1] > up:
        return _signal(method, 1, up, down)
    if closes[-2] >= old_down and closes[-1] < down:
        return _signal(method, -1, down, up)
    return None


def _penetration(bar, upper, lower):
    high, low = bar.high > upper, bar.low < lower
    if high == low:
        return 0
    return 1 if high else -1


def _turtle(method, bars):
    """Replay the S1 hypothetical sequential breakout, including skipped winners.

    At least one observable prior completed outcome is required for S1.
    A two-sided penetration without a known intraday sequence invalidates the
    prior outcome. Current entry bars that could also stop out are vetoed.
    Entries use strict penetration at bar resolution (no tick interpolation).
    """
    period = 20 if method == "TURTLE_S1_20" else 55
    if len(bars) <= period:
        return None
    n = _atr(bars, 20)
    last_won = None
    shadow = None
    for i in range(20, len(bars)-1):
        b = bars[i]
        if shadow:
            side, entry, stop = shadow
            exit_high, exit_low = _channel(bars, i, 10)
            level = max(stop, exit_low) if side == 1 else min(stop, exit_high)
            touched = b.low < level if side == 1 else b.high > level
            if touched:
                fill = min(b.open, level) if side == 1 else max(b.open, level)
                last_won = (fill-entry)*side > 0
                shadow = None
            continue
        up, down = _channel(bars, i, 20)
        side = _penetration(b, up, down)
        if side:
            entry = max(b.open, up) if side == 1 else min(b.open, down)
            stop = entry - side * 2 * n[i-1]
            if (side == 1 and b.low <= stop) or (side == -1 and b.high >= stop):
                last_won = None
            else:
                shadow = side, entry, stop
        elif b.high > up and b.low < down:
            last_won = None
    if method == "TURTLE_S1_20" and (shadow is not None or last_won is not False):
        return None
    if method == "TURTLE_S1_FAILSAFE_55" and last_won is not True:
        return None
    upper, lower = _channel(bars, len(bars)-1, period)
    b = bars[-1]
    side = _penetration(b, upper, lower)
    if not side:
        return None
    entry = max(b.open, upper) if side == 1 else min(b.open, lower)
    stop = entry - side * 2 * n[-2]
    if (side == 1 and b.low <= stop) or (side == -1 and b.high >= stop):
        return None
    return _signal(method, side, entry, stop)


def _supertrend(method, bars):
    if len(bars) < 12:
        return None
    atr = _atr(bars, 10)
    side = -1
    upper = lower = None
    for i in range(9, len(bars)):
        b = bars[i]
        mid = (b.high + b.low)/2
        up, down = mid + 3*atr[i], mid - 3*atr[i]
        old_side = side
        if upper is None:
            upper, lower = up, down
            continue
        upper = up if up < upper or bars[i-1].close > upper else upper
        lower = down if down > lower or bars[i-1].close < lower else lower
        if side == -1 and b.close > upper:
            side = 1
        elif side == 1 and b.close < lower:
            side = -1
        if i == len(bars)-1 and side != old_side:
            return _signal(method, side, b.close, lower if side == 1 else upper)
    return None


def _sar(method, bars):
    if len(bars) < 4:
        return None
    side = 1 if bars[1].close > bars[0].close else -1
    high, low = _channel(bars, 2, 2)
    sar, extreme = (low, high) if side == 1 else (high, low)
    accel = .02
    for i in range(2, len(bars)):
        b = bars[i]
        projected = sar + accel * (extreme - sar)
        high, low = _channel(bars, i, 2)
        sar = min(projected, low) if side == 1 else max(projected, high)
        reversed_now = b.low < sar if side == 1 else b.high > sar
        if reversed_now:
            level = sar
            side *= -1
            sar = extreme
            extreme = b.high if side == 1 else b.low
            accel = .02
            if i == len(bars)-1:
                return _signal(method, side, level, sar)
        elif (side == 1 and b.high > extreme) or (side == -1 and b.low < extreme):
            extreme = b.high if side == 1 else b.low
            accel = min(.2, accel + .02)
    return None


def breakout_signal(variant, bars):
    if variant not in METHODS or not bars:
        return None
    for b in bars:
        values = tuple(getattr(b, key, None) for key in ("open", "high", "low", "close"))
        try:
            if any(type(v) not in (int, float) or not isfinite(v) or v <= 0 for v in values):
                return None
        except OverflowError:
            return None
        if b.low > min(b.open, b.close) or b.high < max(b.open, b.close):
            return None
    if variant.startswith("TURTLE"):
        return _turtle(variant, bars)
    if variant == "SUPERTREND_FLIP":
        return _supertrend(variant, bars)
    if variant == "PARABOLIC_SAR_FLIP":
        return _sar(variant, bars)
    return _band_breakout(variant, bars)


def detect(method, bars):
    result = breakout_signal(method, bars)
    return result is not None and result.direction == "LONG"
