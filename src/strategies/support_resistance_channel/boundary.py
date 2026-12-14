"""Reactions at a previously established channel edge, measured on completed bars."""

from dataclasses import dataclass
from math import isfinite


BOUNDARY_METHODS = {
    "BOUNDARY_REJECTION": 2,
    "WICK_SWEEP_RECLAIM": 2,
    "FAILED_CLOSE_REENTRY": 3,
    "LOW_VOLUME_SWEEP_RETEST": 3,
    "DOUBLE_TEST_HOLD": 4,
    "BOUNDARY_VWAP_RECLAIM": 2,
}


@dataclass(frozen=True)
class _EdgeBar:
    # Prices are oriented so moving into the channel from the traded edge is positive.
    open: float
    high: float
    low: float
    close: float
    volume: float
    edge: float
    far: float

    @property
    def tolerance(self):
        return (self.far - self.edge) * 0.05

    def ordinary_touch(self):
        return self.edge <= self.low <= self.edge + self.tolerance and self.close > self.edge

    def sweep(self):
        return self.low < self.edge and self.open >= self.edge and self.close > self.edge


def _oriented(bar, bounds, sign):
    try:
        lower, upper = bounds
        values = (lower, upper, bar.open, bar.high, bar.low, bar.close, bar.volume)
        if not all(type(v) in (int, float) and isfinite(v) and v > 0 for v in values):
            return None
        if lower >= upper or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high:
            return None
        if sign == 1:
            return _EdgeBar(bar.open, bar.high, bar.low, bar.close, bar.volume, lower, upper)
        return _EdgeBar(-bar.open, -bar.low, -bar.high, -bar.close, bar.volume, -upper, -lower)
    except (AttributeError, OverflowError, TypeError, ValueError):
        return None


def _confirmed_setup(method, rows):
    first, last = rows[0], rows[-1]
    if not last.edge < last.close < last.far or last.close <= last.open:
        return None

    if method == "BOUNDARY_REJECTION":
        if not first.ordinary_touch() or first.close <= first.open:
            return None
        pivot = first.high
    elif method == "WICK_SWEEP_RECLAIM":
        if not first.sweep():
            return None
        pivot = first.high
    elif method == "FAILED_CLOSE_REENTRY":
        reentry = rows[1]
        if first.open < first.edge or first.close >= first.edge or reentry.close <= reentry.edge:
            return None
        pivot = reentry.high
    elif method == "LOW_VOLUME_SWEEP_RETEST":
        retest = rows[1]
        if (not first.sweep() or not retest.ordinary_touch()
                or retest.low <= first.low or retest.volume >= first.volume
                or retest.high - retest.low >= first.high - first.low):
            return None
        pivot = retest.high
    else:
        reaction, retest = rows[1:3]
        if (not first.ordinary_touch() or not retest.ordinary_touch()
                or reaction.low <= reaction.edge + reaction.tolerance
                or reaction.high <= max(first.high, retest.high)):
            return None
        pivot = reaction.high

    stop = min(row.low for row in rows[:-1])
    # Intrabar sequencing is unknown when the confirmation bar itself breached invalidation.
    if last.low <= stop or not stop < pivot < last.close:
        return None
    return pivot, stop, last.far


def detect_boundary(method, side, bars, bounds):
    """Return absolute trigger, invalidation and opposite rail; bounds must be causal."""
    count = BOUNDARY_METHODS.get(method)
    if side not in ("LONG", "SHORT") or count is None or len(bars) != len(bounds) or len(bars) < count:
        return None
    sign = 1 if side == "LONG" else -1
    rows = [_oriented(bar, rail, sign) for bar, rail in zip(bars[-count:], bounds[-count:])]
    if any(row is None for row in rows):
        return None
    if any(row.high >= row.far for row in rows):
        return None
    if method == "BOUNDARY_VWAP_RECLAIM":
        # Anchor VWAP to the supplied regular-session open. Exclude the confirmation bar.
        history = [_oriented(bar, rail, sign) for bar, rail in zip(bars[:-1], bounds[:-1])]
        if len(history) < 2 or any(row is None for row in history):
            return None
        volume = sum(row.volume for row in history)
        vwap = sum(((row.high + row.low + row.close) / 3) * row.volume for row in history) / volume
        prior, last = rows
        if not (prior.ordinary_touch() and prior.close <= vwap < last.close < last.far
                and last.close > last.open and last.low > prior.low and last.edge < vwap):
            return None
        decision = (vwap, prior.low, last.far)
    else:
        decision = _confirmed_setup(method, rows)
    return tuple(sign * level for level in decision) if decision else None
