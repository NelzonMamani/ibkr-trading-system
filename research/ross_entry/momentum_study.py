"""Offline completed-bar research. No broker API, wall clock, or network.

Bar times are exchange session slots, beginning at zero. Money amounts
are cents except for net100, which is in hundredths of a cent. This is
a delayed bar-open proxy, never evidence of a subsecond execution.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import groupby, product
from math import ceil, floor, isfinite
from statistics import median

from .costs import adverse, fee100, net100


@dataclass(frozen=True)
class Bar:
    day: date
    symbol: str
    slot: int
    opening: float
    high: float
    low: float
    close: float
    volume: int

    def __post_init__(self):
        prices = self.opening, self.high, self.low, self.close
        if (type(self.day) is not date or not isinstance(self.symbol, str)
                or not self.symbol.strip() or type(self.slot) is not int or self.slot < 0
                or type(self.volume) is not int or self.volume < 0
                or not all(isfinite(x) and x > 0 for x in prices)
                or not self.low <= min(self.opening, self.close)
                <= max(self.opening, self.close) <= self.high):
            raise ValueError("invalid session bar")


@dataclass(frozen=True)
class Alert:
    bar: Bar
    setups: frozenset
    trend: bool
    relative: float | None
    volume_surge: bool
    strength: float
    vwap: float
    atr: float


def observations(bars, opening_slots):
    """Compute features using completed bars, including inactive time slots.

    Relative volume uses up to 20 prior sessions at the same bar index.
    No partial prefix across a missing slot. Zero-volume bars are not signals.
    """
    if type(opening_slots) is not int or opening_slots < 1:
        raise ValueError("invalid opening range")
    history = defaultdict(list)
    ordered = sorted(bars, key=lambda b: (b.day, b.symbol, b.slot))
    for (_, symbol), data in groupby(ordered, key=lambda b: (b.day, b.symbol)):
        prior = []
        volume = turnover = 0
        ranges = []
        for b in data:
            if b.slot != len(prior):
                if b.slot < len(prior):
                    raise ValueError("duplicate bar")
                break
            volume += b.volume
            turnover += (b.close + b.high + b.low) * b.volume / 3
            anchor = turnover / volume if volume else b.close
            slot_history = history[symbol, b.slot]
            typical = median(slot_history[-20:]) if len(slot_history) >= 3 else 0
            relative = volume / typical if typical else None
            slot_history.append(volume)
            if not prior:
                fast = slow = last_vwap = b.close
            fast += .5 * (b.close - fast)
            slow += (2 / 9) * (b.close - slow)
            last = prior[-1].close if prior else b.opening
            ranges.append(max(b.high, last) - min(b.low, last))
            atr = sum(ranges[-8:]) / min(len(ranges), 8)
            if (len(prior) >= max(3, opening_slots) and b.volume and prior[-1].volume
                    and 100 <= b.close <= 2000 and b.high > b.low and atr > 0):
                level = max(p.high for p in prior[:opening_slots])
                top = max(p.high for p in prior[-3:])
                labels = set()
                if last <= level < b.close:
                    labels.add("open")
                if b.close > top:
                    labels.add("break")
                if last <= last_vwap and b.close > anchor:
                    labels.add("reclaim")
                if (prior[-1].close <= prior[-1].opening and b.close > prior[-1].high
                        and b.close > anchor and b.low >= min(p.low for p in prior[-3:])):
                    labels.add("pullback")
                if labels and b.close > b.opening:
                    recent_volume = median(p.volume for p in prior[-3:])
                    yield Alert(
                        b, frozenset(labels), b.close >= anchor and fast > slow, relative,
                        0 < 1.5 * recent_volume <= b.volume,
                        (b.close - b.low) / (b.high - b.low), anchor, atr,
                    )
            last_vwap = anchor
            prior.append(b)


@dataclass(frozen=True, order=True)
class Rule:
    family: str = "break"
    filter_name: str = "none"
    min_strength: float = 0
    exit_name: str = "time"

    def __post_init__(self):
        if (self.family not in ("open", "break", "pullback", "reclaim", "range", "recover", "any")
                or self.filter_name not in ("none", "trend", "activity", "surge", "agreement", "confluence")
                or not 0 <= self.min_strength <= 1
                or self.exit_name not in ("time", "target", "trail", "fade")):
            raise ValueError("invalid research rule")

    def accepts(self, a):
        families = {"range": {"open", "break"}, "recover": {"pullback", "reclaim"}}
        matched = self.family == "any" or bool(a.setups & families.get(self.family, {self.family}))
        active = a.relative is not None and a.relative >= 1.5
        evidence = {
            "none": True, "trend": a.trend, "activity": active,
            "surge": a.volume_surge, "agreement": a.trend and (active or a.volume_surge),
            "confluence": len(a.setups) >= 2,
        }
        return matched and a.strength >= self.min_strength and evidence[self.filter_name]


def candidates():
    """Finite, declared search space. Order has no performance meaning."""
    for family, gate, strength, exit_name in product(
            ("open", "break", "pullback", "reclaim", "range", "recover", "any"),
            ("none", "trend", "activity", "surge", "agreement", "confluence"),
            (0, .65, .85), ("time", "target", "trail", "fade")):
        yield Rule(family, gate, strength, exit_name)


@dataclass(frozen=True)
class Ticket:
    alert: Alert
    shares: int
    reserve: int
    entry_slot: int
    paid: int
    exit_slot: int | None
    sold: int | None
    net: int | None
    reason: str


def plan(a, available, extra):
    """Size at the precommitted ceiling. No volume or price from the fill bar."""
    b = a.bar
    distance = max(2, ceil(a.atr))
    cap = floor(b.close) + 4
    stop = max(1, floor(b.close) - distance)
    worst = max(1, stop - adverse(stop, extra))
    cash = min(18_500, available)
    for n in range(min(cash // cap, b.volume // 100), 0, -1):
        reserve = cap * n + (fee100(n, cap) + 99) // 100
        if reserve <= cash and net100(n, cap, worst) >= -20_000:
            return n, reserve, cap, stop
    return None


def simulate(a, lookup, terms, exit_name, extra):
    """Signal at the close of i, wait one full bar, buy on i+2.

    Require positive volume for the entry bar open proxy. Missing or inactive
    exit bars defer sale, never erase the position. Four-bar time stop. A
    discretionary sale decided on bar j can first use the open of j+2.
    """
    n, reserve, cap, stop = terms
    start = a.bar.slot + 2
    first = lookup.get(start)
    if not first or not first.volume:
        return None
    ask = ceil(first.opening)
    paid = ask + adverse(ask, extra)
    if paid > cap:
        return None
    due, reason = start + 4, "time"
    best = paid
    if first.opening <= stop:
        # The resting order could have filled through the stop. The next
        # open is the earliest protective exit proxy after seeing that gap.
        due, reason = start + 1, "gap"
    for slot in range(start, due - 1):
        b = lookup.get(slot)
        if not b or not b.volume:
            continue
        best = max(best, b.close)
        if b.close <= stop:
            reason = "stop"
        elif exit_name == "target" and b.close >= paid + (paid - stop):
            reason = "target"
        elif exit_name == "trail" and best > paid and b.close <= best - a.atr:
            reason = "trail"
        elif exit_name == "fade" and b.close < max(a.vwap, b.opening):
            reason = "fade"
        else:
            continue
        due = slot + 2
        break
    for j in sorted(x for x in lookup if x >= due):
        sale = lookup[j]
        if sale.volume:
            bid = floor(sale.opening)
            sold = max(1, bid - adverse(bid, extra))
            return Ticket(a, n, reserve, start, paid, j, sold, net100(n, paid, sold), reason)
    return Ticket(a, n, reserve, start, paid, None, None, None, "unpriced")


@dataclass(frozen=True)
class Result:
    tickets: tuple
    cash_left: int

    @property
    def complete(self):
        return all(t.net is not None for t in self.tickets)

    @property
    def wins(self):
        return sum(t.net is not None and t.net > 0 for t in self.tickets)

    @property
    def net(self):
        return sum(t.net for t in self.tickets) if self.complete else None


class Study:
    """Long-only research account. Session lengths must be known in advance."""
    def __init__(self, bars, minutes, slots):
        if minutes not in (5, 15):
            raise ValueError("use 5 or 15 minute bars")
        self.tape = defaultdict(dict)
        self.slots = dict(slots)
        bars = list(bars)
        for b in bars:
            if b.day not in slots or not 0 <= b.slot < slots[b.day]:
                raise ValueError("outside supplied calendar")
            tape = self.tape[b.day, b.symbol]
            if b.slot in tape:
                raise ValueError("duplicate bar")
            tape[b.slot] = b
        self.alerts = sorted(
            observations(bars, 15 // minutes),
            key=lambda a: (a.bar.day, a.bar.slot, -a.strength, a.bar.symbol),
        )

    def run(self, rule, days, extra=0):
        if type(extra) is not int or extra < 0:
            raise ValueError("invalid cost")
        allowed = set(days)
        cash = 200_000
        trades = []
        active = None
        for a in self.alerts:
            b = a.bar
            if b.day not in allowed:
                continue
            if active != b.day:
                active, occupied, daily, losses, seen = b.day, -1, 0, 0, set()
            if b.slot + 6 >= self.slots[b.day] or b.slot < occupied or b.symbol in seen:
                continue
            if daily <= -100_000 or losses >= 3 or not rule.accepts(a):
                continue
            terms = plan(a, cash, extra)
            if not terms:
                continue
            ticket = simulate(a, self.tape[b.day, b.symbol], terms, rule.exit_name, extra)
            occupied = b.slot + 2
            if not ticket:
                continue
            seen.add(b.symbol)
            trades.append(ticket)
            cash -= ticket.reserve
            if ticket.net is None:
                break
            occupied = ticket.exit_slot
            daily += ticket.net
            losses = losses + 1 if ticket.net < 0 else 0
        return Result(tuple(trades), cash)


def choose(study, training, minimum=8, rules=None):
    """Train only on supplied dates. Require coverage under both cost models.

    Return the best worst-case net and the full audit log. Abstain if no
    candidate is profitable under both scenarios or there is no improvement
    over an eligible baseline. Win rate alone never determines selection.
    """
    if minimum < 1:
        raise ValueError("invalid coverage")
    training = tuple(training)
    trials = []
    for rule in candidates() if rules is None else rules:
        base, stressed = (study.run(rule, training, e) for e in (0, 2))
        trials.append((rule, base, stressed))
    def rank(t):
        _, a, b = t
        if any(not x.complete or len(x.tickets) < minimum or
               len({q.alert.bar.day for q in x.tickets}) < 3 for x in (a, b)):
            return None
        return min(a.net, b.net), a.net, min(a.wins, b.wins)
    valid = [(rank(t), t[0]) for t in trials if rank(t) is not None]
    best = max(valid, default=None)
    prior = next((rank(t) for t in trials if t[0] == Rule()), None)
    if best is None or best[0][0] <= 0 or (prior and best[0][:2] <= prior[:2]):
        return None, trials
    return best[1], trials
