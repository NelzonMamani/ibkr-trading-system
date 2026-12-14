"""Price fails to reach a trending channel edge, then crosses its midpoint."""

from math import isfinite


WEAKENING_METHODS = {"FAILED_RAIL_REACH_MIDPOINT_BREAK": 4}


def detect_weakening(method, side, bars, bounds):
    if (method not in WEAKENING_METHODS or side not in ("LONG", "SHORT")
            or len(bars) != len(bounds) or len(bars) < 4):
        return None
    leg = bars[-4:]
    rails = bounds[-4:]
    if any(not (isfinite(lo) and isfinite(hi) and 0 < lo < hi) for lo, hi in rails):
        return None
    if any(not (all(isfinite(v) for v in (b.open, b.high, b.low, b.close, b.volume))
                and 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
                and b.volume > 0) for b in leg):
        return None
    # Reflect a falling channel so the same four observations test both directions.
    sign = 1 if side == "SHORT" else -1
    outer = [hi if sign == 1 else -lo for lo, hi in rails]
    inner = [lo if sign == 1 else -hi for lo, hi in rails]
    peaks = [b.high if sign == 1 else -b.low for b in leg]
    closes = [sign * b.close for b in leg]
    mid = [(near + far) / 2 for near, far in zip(inner, outer)]
    if not (outer[0] < outer[-1] and inner[0] < inner[-1]):
        return None
    near_edge = outer[0] - 0.1 * (outer[0] - inner[0])
    short_of_edge = outer[2] - 0.1 * (outer[2] - inner[2])
    if not (near_edge <= peaks[0] <= outer[0] and closes[1] < closes[0]
            and peaks[1] < peaks[2] < short_of_edge
            and mid[2] < closes[2] and closes[1] < closes[2]
            and peaks[3] < peaks[2] and inner[3] < closes[3] < mid[3]
            and closes[3] < sign * leg[3].open):
        return None
    return sign * mid[3], sign * peaks[2], sign * inner[3]
