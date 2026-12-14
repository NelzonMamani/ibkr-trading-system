"""Classify an already completed range formation before evaluating a fade.

All thresholds are predeclared research parameters, measured relative to box
height. No probe, entry, or subsequent bar belongs to the formation.
"""

from math import isfinite


def _valid_bar(bar):
    values = (bar.open, bar.high, bar.low, bar.close, bar.volume)
    return (all(type(v) in (float, int) and isfinite(v) and v > 0 for v in values)
            and bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high)


def measure_range(formation):
    """Return two historically observed rails, or None for an unbalanced sample."""
    if len(formation) < 6 or not all(_valid_bar(bar) for bar in formation):
        return None
    low = min(bar.low for bar in formation)
    high = max(bar.high for bar in formation)
    width = high - low
    if width <= 0:
        return None
    zone = 0.1 * width
    for touches in ([i for i, b in enumerate(formation) if b.low <= low + zone],
                    [i for i, b in enumerate(formation) if b.high >= high - zone]):
        if not touches or touches[-1] - touches[0] < 2:
            return None

    closes = [bar.close for bar in formation]
    net_move = abs(closes[-1] - closes[0])
    path = sum(abs(current - previous) for previous, current in zip(closes, closes[1:]))
    # A numerical drift across a few ticks in a wide box carries little weight.
    if net_move > width * 0.6 or (net_move > width * 0.15 and net_move > path * 0.65):
        return None
    # Persistent acceptance near a single boundary can precede a breakout.
    last_four = closes[-4:]
    if min(last_four) >= high - width * .2 or max(last_four) <= low + width * .2:
        return None
    return low, high
