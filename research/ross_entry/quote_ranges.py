"""Prior-session forecasts for delayed quote ranges. Offline diagnostics only.

Use a single contract and session per receipt-ordered tape. Timestamps are UTC
microseconds. Prices are integer cents. These labels measure sampled books,
not fills, stop guarantees, or the order in which extrema were reached.
"""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from operator import itemgetter

from .costs import adverse, net100
from .reentry import _usable
from .selection import M

_RECEIVED = itemgetter(0)
_DELAY = M // 2


def _current(q, i, at):
    if i < 0:
        return False
    row = q[i]
    return (
        len(row) == 10 and _usable(row)
        and 0 < row[1] <= row[0] <= at
        and at - row[0] <= M and at - row[1] <= 2 * M
        and (not i or q[i - 1][0] < row[0])
    )


@dataclass(frozen=True, slots=True)
class Context:
    at: int
    bid: int
    ask: int
    span: int
    change: int

    def __post_init__(self):
        values = (self.at, self.bid, self.ask, self.span, self.change)
        if (not all(type(v) is int for v in values) or self.at <= 0
                or not 0 < self.bid < self.ask or self.span < abs(self.change)):
            raise ValueError("inconsistent quote context")

    @property
    def day(self):
        return datetime.fromtimestamp(self.at // M, timezone.utc).date()

    def bucket(self):
        # Powers of two keep prices in cents and pool sparse large moves.
        return min(4, self.span.bit_length()), min(3, self.ask - self.bid)


def context(quotes, at):
    """Read only the prefix ending at the decision, including the latest update."""
    if type(at) is not int or at <= 0:
        raise ValueError("invalid decision time")
    end = bisect_right(quotes, at, key=_RECEIVED)
    if not _current(quotes, end - 1, at) or at - quotes[end - 1][0] > _DELAY:
        return None
    last = quotes[end - 1]
    points = []
    for t in range(at - 10 * M, at + 1, M):
        i = bisect_right(quotes, t, hi=end, key=_RECEIVED) - 1
        if i < 0:
            continue
        r = quotes[i]
        if r[2:4] != last[2:4]:
            return None
        if _current(quotes, i, t):
            if points and r[1] < points[-1][1]:
                return None
            points.append(r)
    if len(points) < 8 or len({r[0] for r in points}) < 6:
        return None
    prices = [r[4] for r in points]
    return Context(at, last[4], last[5], max(prices) - min(prices), last[4] - prices[0])


@dataclass(frozen=True, slots=True)
class Outcome:
    """Offsets from the decision ask for purchase and bid for the two extrema."""
    available: int
    purchase: int
    low: int
    high: int

    def __post_init__(self):
        values = (self.available, self.purchase, self.low, self.high)
        if (not all(type(v) is int for v in values) or self.available <= 0
                or self.low > self.high):
            raise ValueError("invalid observed prices or time")


def observe(quotes, x):
    """Retrospective labels only. Do not expose to a decision on the same day.

    Price the first book at least 500 ms after the decision on both clocks.
    Then sample a delayed sale on each of ten one-second horizons from receipt
    of that book. Reject a broken chain or unavailable horizon.
    """
    i = bisect_right(quotes, x.at, key=_RECEIVED) - 1
    if (not _current(quotes, i, x.at) or x.at - quotes[i][0] > _DELAY
            or tuple(quotes[i][4:6]) != (x.bid, x.ask)):
        return None
    prev = quotes[i]
    needed = x.at + _DELAY
    purchase = None
    bids = []
    for j in range(i + 1, len(quotes)):
        row = quotes[j]
        if (not _current(quotes, j, row[0]) or row[2:4] != prev[2:4]
                or row[1] < prev[1] or row[0] - prev[0] > 2 * M
                or row[0] > needed + 2 * M
                or (j + 1 < len(quotes) and quotes[j + 1][0] == row[0])):
            return None
        prev = row
        if row[1] < needed:
            continue
        if purchase is None:
            purchase = row[5] - x.ask
            needed = row[0] + M + _DELAY
            continue
        while row[1] >= needed and len(bids) < 10:
            bids.append(row[4] - x.bid)
            needed += M
        if len(bids) == 10:
            return Outcome(row[0], purchase, min(bids), max(bids))
    return None


@dataclass(frozen=True, slots=True)
class Band:
    count: int
    contracts: int
    ask50: int
    low10: int
    high75: int

    def net_at_high(self, shares, extra=0):
        """Scenario in hundredths of a cent, not expected profit."""
        if (type(shares) is not int or shares <= 0 or type(extra) is not int
                or extra < 0 or min(self.ask50, self.high75) <= 0):
            raise ValueError("invalid scenario")
        paid = self.ask50 + adverse(self.ask50, extra)
        sold = max(1, self.high75 - adverse(self.high75, extra))
        return net100(shares, paid, sold)


def _percentile(values, p):
    return sorted(values)[(len(values) * p - 1) // 100]


def _pack(rows):
    contracts = len({contract for contract, _ in rows})
    if len(rows) < 30 or contracts < 3:
        return None
    return (
        len(rows), contracts,
        _percentile([y.purchase for _, y in rows], 50),
        _percentile([y.low for _, y in rows], 10),
        _percentile([y.high for _, y in rows], 75),
    )


class Ranges:
    """Freeze estimates before a UTC date using earlier, non-overlapping samples."""

    def __init__(self, boundary: date, records):
        if type(boundary) is not date:
            raise ValueError("a calendar date is required")
        self.boundary = boundary
        groups = defaultdict(list)
        next_at = {}
        for contract, x, y in sorted(records, key=lambda r: r[1].at):
            if x.day >= boundary:
                continue
            if x.at < next_at.get(contract, 0):
                continue
            # Thin on the decision clock, even when a label is missing.
            next_at[contract] = x.at + 20 * M
            if y is None or datetime.fromtimestamp(y.available // M, timezone.utc).date() >= boundary:
                continue
            if (not x.at + 11 * M <= y.available <= x.at + 16 * M
                    or min(x.bid + y.low, x.ask + y.purchase) <= 0):
                raise ValueError("inconsistent sample interval or prices")
            for group in (x.bucket(), None):
                groups[group].append((contract, y))
        self._groups = {k: _pack(v) for k, v in groups.items()}

    def estimate(self, x, *, pooled=False):
        if x.day < self.boundary:
            raise ValueError("forecast precedes training cutoff")
        data = self._groups.get(None if pooled else x.bucket())
        if data is None:
            return None
        count, contracts, ask, low, high = data
        if min(x.ask + ask, x.bid + low) <= 0:
            return None
        return Band(count, contracts, x.ask + ask, x.bid + low, x.bid + high)
