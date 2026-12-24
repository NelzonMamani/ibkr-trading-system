"""Causal bid-only Ross trailing experiment. No broker or order interfaces.

All prices are cents. R is fixed at the entry ask minus the initial stop.
Use one latest bid per elapsed second for statistics, every bid for protection.
Widths are research defaults and are never fitted during replay.
"""
from collections import deque
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR


class AdaptiveTrail:
    def __init__(self, entered, ask, stop, horizon=120):
        self.entry, self.active = Decimal(str(ask)), Decimal(str(stop))
        if (not self.entry.is_finite() or not self.active.is_finite()
                or not 0 < self.active < self.entry or entered.utcoffset() is None
                or horizon not in (30, 60, 120)):
            raise ValueError("invalid trail anchor")
        self.risk = self.entry - self.active
        self.entered = self.last = entered
        self.horizon = horizon
        self.gap = 0
        self.samples = deque(maxlen=6)
        self.peak = None
        self.changes = []
        self.exit = None
        self.resets = 0

    def bid(self, when, cents):
        if self.exit:
            return
        price = Decimal(str(cents))
        if (not price.is_finite() or price <= 0 or when <= self.entered or when < self.last):
            raise ValueError("invalid trail bid")
        age = (when-self.entered).total_seconds()
        if age > self.horizon + 30:
            return
        delta = (when-self.last).total_seconds()
        self.gap = max(self.gap, delta)
        self.last = when
        # Prior stop always wins. A gap through it is valued at the observed bid.
        if price <= self.active or age >= self.horizon:
            reason = "TIMEOUT"
            if price <= self.active:
                reason = "RAISED_STOP" if self.changes else "INITIAL_STOP"
            self.exit = dict(reason=reason, seconds=age, exit_bid=float(price),
                             gross_cents=float(price-self.entry),
                             state="GAPPED" if self.gap > 2 else "OBSERVED")
            return
        if delta > 2:
            self.samples.clear()
            self.peak = None
            self.resets += 1
        bucket = int(age)
        if self.samples and self.samples[-1][0] == bucket:
            self.samples.pop()
        self.samples.append((bucket, price))
        self.peak = max(self.peak or price, price)
        if len(self.samples) < 3 or self.peak-self.entry < self.risk/2:
            return
        levels = [v for _, v in self.samples]
        travel = sum(abs(b-a) for a,b in zip(levels, levels[1:]))
        efficiency = (price-levels[0])/travel if travel else Decimal(0)
        noise = travel/(len(levels)-1)
        # Strong directional runs get more room. Flat or reversing bids tighten.
        if efficiency >= Decimal("0.6"):
            regime, base = "RISING", self.risk*3/4
        elif efficiency > 0:
            regime, base = "MIXED", self.risk/2
        else:
            regime, base = "FADING", self.risk/4
        width = min(self.risk*5/4, base+noise)
        distance = max(1, int(width.to_integral_value(rounding=ROUND_CEILING)))
        # Never create an already breached stop from an earlier high.
        candidate = min(self.peak-distance, price-1).to_integral_value(rounding=ROUND_FLOOR)
        if candidate > self.active:
            self.active = candidate
            self.changes.append(dict(seconds=age, bid=float(price), peak=float(self.peak),
                                     stop=int(candidate), regime=regime, distance_cents=distance,
                                     efficiency=float(efficiency), mean_move_cents=float(noise)))

    def snapshot(self):
        result = self.exit or dict(state="INCOMPLETE", gross_cents=None)
        return dict(result, active_stop=float(self.active), max_gap_s=self.gap,
                    raises=len(self.changes), changes=list(self.changes), resets=self.resets,
                    execution_allowed=False, fill_inferred=False)
