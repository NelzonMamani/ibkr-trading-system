"""Confirm a sustained increase in realized variation with a directional breakout."""
from math import isfinite, log
from statistics import median


METHODS = {"REALIZED_VARIANCE_REGIME_BREAK": ("SF_VOLATILITY_EXPANSION", "XL_RANGE_BREAK")}


def detect(method, side, bars, replay, assessed_at):
    count = replay.baseline_bars
    if (method not in METHODS or side not in ("LONG", "SHORT") or type(count) is not int
            or count < 6 or len(bars) < count + 3):
        return None
    formation = bars[-count-3:-3]
    burst = bars[-3:]
    if any(not all(type(v) in (float, int) and isfinite(v) and v > 0
                   for v in (b.open, b.high, b.low, b.close, b.volume))
           or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
           for b in (*formation, *burst)):
        return None
    prior = [log(b.close/a.close)**2 for a, b in zip(formation, formation[1:])]
    changes = [log(b.close/a.close) for a, b in zip([formation[-1], *burst[:2]], burst)]
    variance = sum(r*r for r in changes)
    prior_rate = sum(prior) / len(prior)
    sign = 1 if side == "LONG" else -1
    if (prior_rate <= 0 or variance / 3 < 4 * prior_rate or max(r*r for r in changes) > .75 * variance
            or sum(sign*r > 0 for r in changes) < 2 or sign*changes[-1] <= 0
            or burst[-1].volume < 1.25 * median(b.volume for b in formation)):
        return None
    rail = max(b.high for b in formation) if sign == 1 else min(b.low for b in formation)
    if any(sign*(bar.close-rail) > 0 for bar in burst[:-1]) or sign*(burst[-1].close-rail) <= 0:
        return None
    stop = min(b.low for b in burst[-2:]) if sign == 1 else max(b.high for b in burst[-2:])
    height = max(b.high for b in formation) - min(b.low for b in formation)
    target = rail + sign * height
    furthest = max(b.high for b in burst) if sign == 1 else min(b.low for b in burst)
    if sign*(burst[-1].close-stop) <= 0 or sign*(target-furthest) <= 0:
        return None
    return rail, stop, target
