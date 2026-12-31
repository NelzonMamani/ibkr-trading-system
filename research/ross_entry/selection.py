"""Selection snapshots and book continuity at decision time."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass

M = SECOND = 1_000_000


@dataclass(frozen=True)
class Event:
    segment: str
    symbol: str
    contract: int
    at: int
    selected: bool
    scanner: bool
    quote: bool


class Selection:
    """Use the newest frozen E1 result, including rejects and contract changes."""

    def __init__(self, events):
        self.rows = defaultdict(list)
        for event in events:
            if (
                not event.segment
                or not event.symbol
                or type(event.at) != int
                or event.at <= 0
            ):
                raise ValueError("unscoped evidence")
            self.rows[event.segment, event.symbol].append(event)
        for arr in self.rows.values():
            arr.sort(key=lambda v: v.at)

    def state(self, segment, symbol, contract, now):
        if type(contract) != int or contract <= 0 or type(now) != int:
            raise ValueError
        arr = self.rows.get((segment, symbol), ())
        k = bisect_right(arr, now, key=lambda v: v.at) - 1
        if k < 0 or now - arr[k].at > 2 * SECOND:
            return "NO_RECENT"
        v = arr[k]
        if k and arr[k - 1].at == v.at:
            return "AMBIGUOUS"
        if type(v.contract) != int or v.contract != contract:
            return "REPLACED"
        if v.selected is not True:
            return "PILLARS"
        if v.scanner is not True:
            return "SCANNER"
        if v.quote is not True:
            return "E1_QUOTE"
        return "QUALIFIED"


def state_at(q, j, t):
    if not 0 <= j < len(q):
        return False
    tick = q[j]
    u, m, _st, _sub, b, a, bs, az, ok, _ = tick
    if (
        ok is not True
        or m > u
        or a - b != 1
        or not 100 <= b < a <= 2000
        or min(bs, az) < 20
        or not 0 <= t - u <= 500000
        or not 0 <= t - m <= 2 * M
    ):
        return False
    if j and q[j - 1][0] == u:
        return False
    return not (j + 1 < len(q) and q[j + 1][0] <= t)


def clean(q, j):
    u, m, _s, _sub, b, a, bs, az, ok, _ = q[j]
    return (
        ok is True
        and 0 < b < a
        and min(bs, az) > 0
        and 0 <= u - m <= 2 * M
        and not (j and q[j - 1][0] == u)
        and not (j + 1 < len(q) and q[j + 1][0] == u)
    )


def link(q, j):
    if j <= 0:
        return False
    a, b = q[j - 1], q[j]
    return (
        clean(q, j - 1)
        and clean(q, j)
        and 0 < b[0] - a[0] <= M
        and 0 <= b[1] - a[1] <= 2 * M
        and b[2:4] == a[2:4]
    )


def persistence(prefix, t, seconds=30, dwell=100000, tight=False):
    """Largest ordered advance between two bid prices each displayed for dwell.
    Same-price size updates do not reset the duration. Never bridge an invalid,
    stale or disconnected book, or two subscriptions. Ignore unpublished quotes.
    """
    h = bisect_right(prefix, t, key=lambda y: y[0])
    if not h or not state_at(prefix, h - 1, t):
        return 0, 0, 0
    boundary = t - seconds * M
    # Keep the preceding quote if it spans the boundary. Check links on
    # the original sequence so a duplicate just before it remains visible.
    q = prefix
    if seconds <= 0:
        return 0, 0, 0
    lo = h - 1
    while lo > 0 and q[lo][0] > boundary and link(q, lo):
        if tight and (
            q[lo][0] - q[lo - 1][0] > M // 2 or q[lo][0] - q[lo - 1][1] > 2 * M
        ):
            break
        lo -= 1
    earliest = start = max(boundary, q[lo][0])
    trough = None
    rise = 0
    witnesses = 0
    for j in range(lo, h):
        y = q[j]
        if j != lo and q[j - 1][4] != y[4]:
            start = y[0]
        end = t if j + 1 == h else q[j + 1][0]
        if end - start < dwell:
            continue
        witnesses += 1
        trough = y[4] if trough is None else min(trough, y[4])
        rise = max(rise, y[4] - trough)
    return rise, t - earliest, witnesses
