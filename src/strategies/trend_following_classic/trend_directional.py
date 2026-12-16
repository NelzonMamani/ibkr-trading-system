"""Fresh bullish transitions on completed daily bars. Caller validates OHLC chronology."""

from math import isfinite
from sys import float_info

METHODS = frozenset({"DMI_ADX_TREND", "AROON_LEADERSHIP", "ICHIMOKU_CLOUD_BREAK",
                     "ICHIMOKU_TENKAN_KIJUN"})


def _directional_states(bars, period=14):
    """Wilder smoothing, seeded by the first full period of directional moves."""
    plus = minus = 0.0
    movement_scale = 1.0
    # Each smoothed sum is bounded by period times the largest move.
    # Reserve room for the DX numerator's factor of 100 as well.
    scale_limit = 100 * (period + 1)
    safe_movement = float_info.max / scale_limit
    dx_values = []
    adx = None
    states = []
    for i in range(1, len(bars)):
        current, prev = bars[i], bars[i-1]
        up = current.high - prev.high
        down = prev.low - current.low
        if movement_scale == 1.0 and max(up, down) > safe_movement:
            # A common power-of-two scale preserves DX and DI ordering.
            movement_scale = 2.0 ** (-scale_limit.bit_length())
            plus *= movement_scale
            minus *= movement_scale
        if i > period:
            plus -= plus / period
            minus -= minus / period
        plus += up * movement_scale if up > down and up > 0 else 0
        minus += down * movement_scale if down > up and down > 0 else 0
        if i < period:
            continue
        # The common smoothed true-range denominator cancels in DX and DI ordering.
        dx = 100 * abs(plus-minus) / (plus+minus) if plus+minus else 0
        if adx is None:
            dx_values.append(dx)
            if len(dx_values) < period:
                continue
            adx = sum(dx_values) / period
        else:
            adx += (dx-adx) / period
        states.append(plus > minus and adx >= 25)
    return states


def _aroon(bars):
    # 25 intervals contain 26 endpoints. Resolve tied extrema at the latest bar.
    recent = bars[-26:]
    high = max(range(26), key=lambda i: (recent[i].high, i))
    low = min(range(26), key=lambda i: (recent[i].low, -i))
    return high > low and high * 4 >= 70


def _midpoint(left, right):
    midpoint = (left + right) / 2
    if isfinite(midpoint):
        return midpoint
    # Halve first when the sum of finite prices exceeds the float range.
    return left / 2 + right / 2


def _mid(bars, n):
    subset = bars[-n:]
    return _midpoint(max(b.high for b in subset), min(b.low for b in subset))


def _cloud(bars):
    past = bars[:-26]
    return max(_midpoint(_mid(past, 9), _mid(past, 26)), _mid(past, 52))


def detect(method, bars):
    if method not in METHODS:
        return False
    if method == "DMI_ADX_TREND":
        states = _directional_states(bars)
        return len(states) >= 2 and states[-1] and not states[-2]
    if method == "AROON_LEADERSHIP":
        return len(bars) >= 27 and _aroon(bars) and not _aroon(bars[:-1])
    if len(bars) < 79:
        return False
    previous = bars[:-1]
    ceiling = _cloud(bars)
    if method == "ICHIMOKU_CLOUD_BREAK":
        return previous[-1].close <= _cloud(previous) and bars[-1].close > ceiling
    fast, slow = _mid(bars, 9), _mid(bars, 26)
    return (_mid(previous, 9) <= _mid(previous, 26) and fast > slow
            and min(slow, bars[-1].close) > ceiling)
