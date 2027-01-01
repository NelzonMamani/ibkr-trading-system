"""Estimate after-cost outcomes using only earlier sessions.

The reference population consists of hypothetical isolated orders. Estimates
are diagnostics for ranking and abstention. Only Study.run allocates cash.
"""
from dataclasses import dataclass
from datetime import date
from math import log1p

from .momentum_study import Rule, plan, simulate


def features(a):
    """No symbol identity, date, future prices or realized trade size."""
    b = a.bar
    extension = (b.close - a.vwap) / a.atr
    return (
        a.strength, int(a.trend), int(a.volume_surge),
        min(2, log1p(a.relative)) if a.relative is not None else 0,
        int(a.relative is not None),
        min(2, max(-2, extension)) / 2,
        min(2, log1p(a.atr) / 2),
        min(2, log1p(b.volume) / 8),
        min(2, b.close / 500),
        *(int(label in a.setups) for label in ("break", "open", "pullback", "reclaim")),
    )


@dataclass(frozen=True)
class Estimate:
    observations: int
    sessions: int
    unpriced: int
    win_fraction: float | None
    mean_net_usd: float | None


@dataclass(frozen=True)
class History:
    boundary: date
    extra: int
    examples: tuple

    def estimate(self, a):
        if a.bar.day < self.boundary:
            raise ValueError("evaluation must follow training")
        x = features(a)
        # Pick the nearest observation in each instrument-session first.
        nearest = {}
        for key, values, result in self.examples:
            dist = sum((u - v)**2 for u, v in zip(x, values))
            if key not in nearest or dist < nearest[key][0]:
                nearest[key] = (dist, result)
        keys = sorted(nearest, key=lambda k: nearest[k][0])[:24]
        dates = len({key[0] for key in keys})
        net = [nearest[key][1] for key in keys]
        missing = net.count(None)
        n = len(net)
        if n < 12 or dates < 3 or missing:
            return Estimate(n, dates, missing, None, None)
        return Estimate(n, dates, missing, sum(v > 0 for v in net) / n, sum(net) / (10000 * n))


def fit(study, boundary, extra=0):
    """Train on earlier isolated time-exit trades at the specified costs."""
    if type(boundary) is not date or type(extra) is not int or extra < 0:
        raise ValueError("invalid training parameters")
    rows = []
    for a in study.alerts:
        b = a.bar
        if b.day >= boundary:
            break
        if b.slot + 6 >= study.slots[b.day]:
            continue
        terms = plan(a, 200000, extra)
        if terms is None:
            continue
        key = b.day, b.symbol
        t = simulate(a, study.tape[key], terms, "time", extra)
        if t is not None:
            rows.append((key, features(a), t.net))
    return History(boundary, extra, tuple(rows))


@dataclass(frozen=True)
class PositiveForecast:
    """Research filter requiring a positive historical mean at both costs."""
    standard: History
    stress: History
    entry: Rule = Rule()

    def __post_init__(self):
        if (self.standard.boundary != self.stress.boundary or self.entry.exit_name != "time"
                or self.standard.extra != 0 or self.stress.extra != 2):
            raise ValueError("inconsistent training window or exit model")

    @property
    def exit_name(self):
        return "time"

    def accepts(self, a):
        if not self.entry.accepts(a):
            return False
        for h in (self.standard, self.stress):
            value = h.estimate(a).mean_net_usd
            if value is None or value <= 0:
                return False
        return True
