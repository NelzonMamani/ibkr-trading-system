"""Measure P10 rails on completed formation bars and freeze them for a setup.

Each index represents one equally spaced regular-session bar. The caller binds
the timestamp, instrument and completed-bar evidence. The returned early rails
are formation diagnostics: they first become actionable at start_index.
"""

from math import isfinite
from statistics import fmean, pstdev


GEOMETRY_METHODS = frozenset({
    "HORIZONTAL", "ASCENDING", "DESCENDING", "REGRESSION", "DONCHIAN",
    "ATR_ENVELOPE", "BOLLINGER", "RAFF_REGRESSION",
})


def _separate_touches(touches):
    return len(touches) >= 2 and touches[-1] - touches[0] >= 2 and any(
        right - left > 1 for left, right in zip(touches, touches[1:])
    )


def _inclined_rails(sample, ascending):
    # A pivot needs a completed bar on both sides. Fit the last two pivots
    # and discard channels which their own formation bars have violated.
    values = [bar.low if ascending else -bar.high for bar in sample]
    pivots = [i for i in range(1, len(values) - 1)
              if values[i] < min(values[i - 1], values[i + 1])]
    if len(pivots) < 2:
        return None
    left, right = pivots[-2:]
    slope = (values[right] - values[left]) / (right - left)
    if slope <= 0:
        return None
    support = values[left] - slope * left
    tolerance = max(1e-10, abs(support) * 1e-10)
    if any(value < support + slope * i - tolerance for i, value in enumerate(values)):
        return None
    opposite = max((bar.high if ascending else -bar.low) - slope * i
                   for i, bar in enumerate(sample))
    return (support, opposite, slope) if ascending else (-opposite, -support, -slope)


def _coefficients(method, sample):
    low = min(bar.low for bar in sample)
    high = max(bar.high for bar in sample)
    if method == "HORIZONTAL":
        # Five percent of formation height defines each boundary touch zone.
        tolerance = (high - low) * 0.05
        low_touches = [i for i, bar in enumerate(sample) if bar.low <= low + tolerance]
        high_touches = [i for i, bar in enumerate(sample) if bar.high >= high - tolerance]
        if not (_separate_touches(low_touches) and _separate_touches(high_touches)):
            return None
        return low, high, 0
    if method == "DONCHIAN":
        return low, high, 0
    if method in {"ASCENDING", "DESCENDING"}:
        return _inclined_rails(sample, method == "ASCENDING")
    closes = [bar.close for bar in sample]
    center = fmean(closes)
    if method in {"REGRESSION", "RAFF_REGRESSION"}:
        midpoint = (len(sample) - 1) / 2
        slope = (sum((i - midpoint) * (close - center) for i, close in enumerate(closes))
                 / sum((i - midpoint) ** 2 for i in range(len(sample))))
        intercept = center - slope * midpoint
        if method == "RAFF_REGRESSION":
            half_width = max(max(bar.high - (intercept + i * slope),
                                 (intercept + i * slope) - bar.low)
                             for i, bar in enumerate(sample))
        else:
            half_width = 2 * pstdev(close - (intercept + i * slope)
                                    for i, close in enumerate(closes))
        return intercept - half_width, intercept + half_width, slope
    if method == "ATR_ENVELOPE":
        # Finite simple mean of true range over close-to-close observations.
        # The first close seeds the first observation. Freeze the SMA envelope.
        half_width = 1.5 * fmean(max(bar.high, prev.close) - min(bar.low, prev.close)
                                for prev, bar in zip(sample, sample[1:]))
        center = fmean(closes[1:])
    else:
        half_width = 2 * pstdev(closes)
    return center - half_width, center + half_width, 0


def channel_bounds(method, bars, start_index):
    """Return one pair of rails per supplied bar using only bars[:start_index]."""
    if (not isinstance(method, str) or method not in GEOMETRY_METHODS
            or type(start_index) is not int or not 5 <= start_index < len(bars)):
        return None
    sample = bars[:start_index]
    for bar in sample:
        values = tuple(getattr(bar, field, None) for field in ("open", "high", "low", "close"))
        if any(isinstance(v, bool) or not isinstance(v, (int, float))
               or not isfinite(v) or v <= 0 for v in values):
            return None
        op, hi, lo, cl = values
        if not lo <= min(op, cl) <= max(op, cl) <= hi:
            return None
    try:
        coefficients = _coefficients(method, sample)
        if coefficients is None:
            return None
        lower, upper, slope = coefficients
        rails = tuple((lower + slope * i, upper + slope * i) for i in range(len(bars)))
    except (OverflowError, ValueError):
        return None
    return rails if all(0 < lo < hi and isfinite(hi) for lo, hi in rails) else None
