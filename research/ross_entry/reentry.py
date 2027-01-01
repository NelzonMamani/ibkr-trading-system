"""Offline review of already qualified, price-capped entries.

One reviewer per ordered replay. Pass the same contract and trading date to
each decision and its realized net. Market inputs are normalized quote rows
from the entry study. All times are UTC microseconds and prices are cents.
No execution, account or position-management interfaces are used.
"""

from bisect import bisect_right
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter

from .selection import M


@dataclass(frozen=True)
class Window:
    at: int
    bid: int
    ask: int
    rise: int
    pullback: int
    widest: int
    wide_updates: int
    updates: int
    bid_changed: bool
    silence_us: int


@dataclass(frozen=True)
class Review:
    reason: str
    restricted_until: int

    @property
    def keep(self) -> bool:
        return self.reason == "KEEP"


def _usable(row):
    receipt, source, _, _, bid, ask, bid_size, ask_size, valid, _ = row
    values = (receipt, source, bid, ask, bid_size, ask_size)
    return (
        valid is True
        and all(type(v) is int for v in values)
        and 0 < bid < ask
        and min(bid_size, ask_size) > 0
        and 0 <= receipt - source <= 2 * M
    )


def window(quotes, at: int) -> Window | None:
    """Summarize a receipt-ordered, single-contract tape through at.

    Use only the current subscription. Width is counted by valid updates,
    not by shares. The one-second silence test includes both boundaries.
    Missing observations cannot release an entry.
    """
    if type(at) is not int or at <= 0:
        raise ValueError("invalid decision time")
    end = bisect_right(quotes, at, key=itemgetter(0))
    if not end:
        return None
    latest = quotes[end - 1]
    if (
        not _usable(latest)
        or at - latest[0] > M // 2
        or at - latest[1] > 2 * M
        or (end > 1 and quotes[end - 2][0] == latest[0])
    ):
        return None
    start = bisect_right(quotes, at - 3 * M, hi=end, key=itemgetter(0))
    # Filter ties before checking validity so a conflicting update cannot
    # survive just because another update with the same receipt was invalid.
    recent = []
    for _, updates in groupby(quotes[start:end], key=itemgetter(0)):
        row = next(updates)
        if next(updates, None) is not None:
            continue
        if row[2:4] == latest[2:4] and _usable(row):
            recent.append(row)
    bids = [q[4] for q in recent]
    spreads = [q[5] - q[4] for q in recent]
    last = [q for q in recent if q[0] > at - M]
    times = [at - M, *(q[0] for q in last), at]
    return Window(
        at, latest[4], latest[5],
        latest[4] - min(bids), max(bids) - latest[4],
        max(spreads), sum(w >= 3 for w in spreads), len(spreads),
        len({q[4] for q in last}) > 1,
        max(b - a for a, b in zip(times, times[1:])),
    )


class ReentryReview:
    """Track restrictions separately by trading date and contract.

    Feed scheduled observations even while the simulated position slot is
    occupied. Supply cumulative net for this scope from sales received strictly
    before each decision, in hundredths of a cent. A zero balance is neutral.
    """

    def __init__(self):
        self._last = {}
        self._until = {}

    def assess(
        self,
        session: str,
        contract: int,
        book: Window,
        *,
        paid_limit: int,
        realized_net: int,
        one_share_probe: bool = False,
    ) -> Review:
        """Return a research classification. KEEP confers no trading permission."""
        if (
            not isinstance(session, str) or not session.strip()
            or type(contract) is not int or contract <= 0
            or not isinstance(book, Window)
            or type(paid_limit) is not int or paid_limit <= 0
            or type(realized_net) is not int
            or type(one_share_probe) is not bool
        ):
            raise ValueError("invalid review inputs")
        scope = (session, contract)
        if book.at <= self._last.get(scope, 0):
            raise ValueError("duplicate or out-of-order decision")
        self._last[scope] = book.at
        until = self._until.get(scope, 0)
        if book.at >= until:
            until = 0
        if 100 * (book.ask - paid_limit) >= book.ask:
            return Review("DEEP_DISCOUNT", until)
        if (
            one_share_probe and paid_limit == book.ask + 1
            and not book.bid_changed and book.silence_us > 600_000
        ):
            return Review("QUIET_BOOK", until)
        # An extension renews the restriction even on a weak recovery.
        if (
            realized_net > 0 and paid_limit == book.ask
            and book.rise >= 10 and 2 * book.wide_updates > book.updates
        ):
            until = book.at + 1_800 * M
            self._until[scope] = until
            return Review("EXTENDED_AFTER_GAIN", until)
        if until and (book.widest > 5 or book.pullback > 1):
            return Review("AWAIT_RECOVERY", until)
        return Review("KEEP", until)
