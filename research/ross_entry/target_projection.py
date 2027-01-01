"""Research-only review of a discretionary target touch after a pullback.

Receipts and source times are UTC microseconds. Prices are integer cents.
No order submission, price fills or changes to an existing policy.
"""

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from operator import itemgetter

from .costs import adverse, net100
from .reentry import _usable
from .selection import M


@dataclass(frozen=True, slots=True)
class TargetReview:
    """Projection is a bid estimate. A trigger is a receipt time, never a fill."""

    reason: str
    projection: int | None = None
    trigger_us: int | None = None


def _linked(row, previous, end):
    if not isinstance(row, Sequence) or len(row) != 10:
        return False
    if any(type(row[k]) is not int for k in (0, 1, 4, 5, 6, 7)):
        return False
    if not (0 < row[1] <= row[0] < end and row[0] - row[1] <= 2 * M):
        return False
    if min(row[4:8]) <= 0 or None in row[2:4] or type(row[8]) is not bool:
        return False
    return previous is None or (
        0 < row[0] - previous[0] <= 2 * M
        and row[1] >= previous[1]
        and tuple(row[2:4]) == tuple(previous[2:4])
    )


def _profit_bid(paid, shares, extra, high):
    """First observed-price increment that clears modeled costs, bounded by high."""
    low = paid
    while low <= high:
        mid = (low + high) // 2
        sold = max(1, mid - adverse(mid, extra))
        if net100(shares, paid, sold) > 0:
            high = mid - 1
        else:
            low = mid + 1
    return low  # Above the initial high when even that bid fails.


def _project(history, at, risk, shares):
    # Last known bid on each of eight one-second anchors before the touch.
    bids = []
    heavy = 0
    for anchor in range(at - 8 * M, at, M):
        j = bisect_right(history, anchor, key=itemgetter(0)) - 1
        if j < 0 or anchor - history[j][0] > M or history[j][6] < shares:
            return None
        row = history[j]
        bids.append(row[4])
        heavy += row[7] >= 10 * row[6]

    early, late = sorted(bids[:4]), sorted(bids[4:])
    # Twice the difference of medians keeps half-cent observations exact.
    rise2 = sum(late[1:3]) - sum(early[1:3])
    pullback = max(max(bids[:i]) - b for i, b in enumerate(bids[1:], 1))
    current = history[-1][4]
    if (
        current > max(bids) and late[0] > early[0] and bids[-1] > bids[-2]
        and 2 * pullback >= risk and rise2 >= risk and heavy < 4
    ):
        return current + min(2 * risk, rise2)
    return None


def review_target(
    quotes: Iterable[Sequence], *, entry_us: int, target_us: int,
    session_end_us: int, paid: int, stop: int, target: int, shares: int,
    extra: int = 0,
) -> TargetReview:
    """Assess an existing ordinary target, then replay an optional extension.

    Supply one contract's ordered normalized books starting with its purchase,
    the target decision time, and the exclusive end of the current session
    phase. Paid includes entry slippage. Extra is the additional sale slippage.
    Protective exits and other prior decisions must already have taken priority.

    No projection leaves the original decision unchanged. A projection without
    a trigger indicates unresolved evidence. Price any hypothetical sale
    separately, respecting both source and receipt latency and available size.
    """
    terms = (entry_us, target_us, session_end_us, paid, stop, target, shares, extra)
    if (
        any(type(v) is not int for v in terms)
        or not 0 < entry_us <= target_us < session_end_us
        or not 0 < stop < paid < target or shares <= 0 or extra < 0
    ):
        raise ValueError("invalid position or review time")
    if not 8 * M <= target_us - entry_us < 60 * M:
        return TargetReview("AGE")

    tape = iter(quotes)
    history = []
    previous = None
    for row in tape:
        if not _linked(row, previous, session_end_us) or not _usable(row):
            return TargetReview("INVALID_BOOK")
        if (previous is None and row[0] != entry_us) or row[0] > target_us:
            return TargetReview("MISSING_BOOK")
        if row[4] <= stop:
            return TargetReview("STOP_TOUCHED")
        history.append(row)
        previous = row
        if row[0] == target_us:
            break
    else:
        return TargetReview("MISSING_BOOK")

    peak, ask, size, offered = history[-1][4:8]
    if peak < target or ask - peak > 3 or min(size, offered) < 10 * shares:
        return TargetReview("WEAK_BOOK")
    risk = paid - stop
    profit_bid = _profit_bid(paid, shares, extra, peak)
    if 2 * (peak - profit_bid) < risk:
        return TargetReview("COST")
    projection = _project(history, target_us, risk, shares)
    if projection is None:
        return TargetReview("NO_RECOVERY")

    floor = max(profit_bid, paid + risk)
    deadline = min(entry_us + 60 * M, target_us + 30 * M)
    lock = down = None
    pending_stop = False
    for row in tape:
        if not _linked(row, previous, session_end_us):
            return TargetReview("GAP", projection)
        previous = row
        now, bid = row[0], row[4]
        if bid == row[5]:
            # Locked prices cannot be used to sell. Preserve a stop touch.
            if lock is None:
                lock = now
            if now - lock > 10_000:
                return TargetReview("LOCK", projection)
            pending_stop |= bid <= stop
            continue
        if not _usable(row) or (lock is not None and now - lock > 10_000):
            return TargetReview("GAP", projection)
        lock = None
        if pending_stop or bid <= stop:
            return TargetReview("STOP", projection, now)
        if bid <= floor:
            return TargetReview("FLOOR", projection, now)
        if row[6] < shares:
            return TargetReview("SIZE", projection, now)
        if now >= deadline:
            return TargetReview("TIME", projection, now)
        if bid >= projection:
            return TargetReview("FORECAST", projection, now)
        peak = max(peak, bid)
        if peak - bid < risk:
            down = None
        elif down is None:
            down = now
        elif now - down >= 6 * M:
            return TargetReview("REVERSAL", projection, now)
    return TargetReview("END", projection)
