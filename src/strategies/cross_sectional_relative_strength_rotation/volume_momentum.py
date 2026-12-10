"""Price momentum confirmed by recent up-day participation on matched daily bars."""
from math import isfinite


def volume_momentum_score(closes, volumes):
    """63-session positive momentum times positive 20-session signed-volume fraction.

    Closes and split-consistent share volumes must come from the same verified
    daily session receipts. Zero denotes a valid nonqualifier and None bad data.
    Flat sessions contribute volume to the denominator only.
    """
    if (not isinstance(closes, (list, tuple)) or not isinstance(volumes, (list, tuple))
            or len(closes) < 64 or len(volumes) != len(closes)):
        return None
    prices, volume = closes[-64:], volumes[-20:]
    if not all(type(v) in (float, int) and isfinite(v) and v > 0 for v in (*prices, *volume)):
        return None
    total = sum(volume)
    if not isfinite(total):
        return None
    flow = sum(((end > start) - (end < start)) * weight
               for start, end, weight in zip(prices[-21:-1], prices[-20:], volume))
    momentum = prices[-1]/prices[0] - 1
    if not isfinite(momentum):
        return None
    return max(0.0, momentum) * max(0.0, flow / total)
