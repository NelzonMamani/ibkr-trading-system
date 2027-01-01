"""Retrospective sensitivity for an order modeled as cancelled or expired.

No order, broker, account or book mutation. Only a broker acknowledgment or
execution report could resolve whether the order was still working.
"""

from dataclasses import dataclass

from .costs import adverse
from .reentry import _usable
from .selection import M


@dataclass(frozen=True)
class Exposure:
    reason: str
    cancel_at: int
    received: int
    source: int
    ask: int
    stop_touched: bool


def possible_late_fill(
    books, at: int, *, shares: int, stop: int, paid_limit: int,
    first_only: bool, extra_cents: int = 0,
    minimum_delay_us: int = 500_000, cancel_delay_us: int = 500_000,
) -> Exposure | None:
    """Test a modeled miss against actual recorded offers for up to three seconds.

    books starts with the decision quote and contains later updates for one
    contract. A break requests cancellation when it is observed, without a
    separate stale-data timer. Count no offers during an unobserved interval.
    A return of None means insufficient evidence for this scenario.
    """
    args = (at, shares, stop, paid_limit, extra_cents, minimum_delay_us, cancel_delay_us)
    if (
        any(type(x) is not int for x in args) or type(first_only) is not bool
        or min(at, shares, stop, paid_limit) <= 0 or min(extra_cents, cancel_delay_us) < 0
        or minimum_delay_us < M // 2
    ):
        raise ValueError("invalid order assumptions")
    if (
        not books or not _usable(books[0])
        or not 0 <= at - books[0][0] <= M // 2
        or at - books[0][1] > 2 * M or stop >= books[0][4]
    ):
        raise ValueError("invalid decision quote or stop")

    deadline = at + minimum_delay_us
    cancel_at = None
    reason = ""
    touched = False
    for i in range(1, len(books)):
        prior, row = books[i - 1], books[i]
        received, source = row[:2]
        if (
            received > at + 3 * M or row[2:4] != books[0][2:4]
            or received <= max(at, prior[0]) or source < prior[1]
            or (i + 1 < len(books) and books[i + 1][0] <= received)
        ):
            return None
        valid = _usable(row)
        touched = touched or (valid and row[4] <= stop)
        gap = received - prior[0] > 2 * M
        if cancel_at is None and (touched or gap or not valid):
            cancel_at = received
            reason = "STOP" if touched else "GAP" if gap else "BOOK"
        if cancel_at is not None and received >= cancel_at + cancel_delay_us:
            return None
        if not valid or min(received, source) < deadline:
            continue
        ask = row[5]
        if row[7] >= shares and ask + adverse(ask, extra_cents) <= paid_limit:
            if cancel_at is None:
                return None
            return Exposure(reason, cancel_at, received, source, ask, touched)
        if first_only:
            return None
    return None
