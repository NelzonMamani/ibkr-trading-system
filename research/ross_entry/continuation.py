"""Offline confirmation for an optional stalled-gain exit.

Prices are integer cents. Times are UTC microseconds. This module has no
order interface and never chooses a fill price or changes a protective exit.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .reentry import _usable
from .selection import M


@dataclass(frozen=True, slots=True)
class Continuation:
    """Whether to defer a discretionary sale to the original management plan."""

    hold: bool
    reason: str
    votes: int = 0


def review_continuation(
    quotes: Iterable[Sequence], *, entry_us: int, as_of_us: int,
    paid: int, stop: int, shares: int,
) -> Continuation:
    """Evaluate five completed seconds of support when a gain stalls.

    Supply receipt-ordered normalized books for a single contract starting
    at its purchase. The caller checks eligibility and continuity through the
    stall, and always gives protective exits, targets and time limits priority.
    A false decision leaves the existing discretionary rule in force.

    Freeze evidence at age 25 seconds. In each second beginning at ages
    20 through 24 use only the final receipt, strictly before the next
    boundary. No repeated weighting of rapidly updating quotes. A hold needs
    five bids at least one initial risk unit above the paid price, a final
    bid-size advantage, and persistent or exceptionally strong support.
    """
    if (
        any(type(v) is not int or v <= 0 for v in (entry_us, as_of_us, paid, stop, shares))
        or as_of_us < entry_us or paid <= stop
    ):
        raise ValueError("invalid position or review time")
    if as_of_us < entry_us + 25 * M:
        return Continuation(False, "TOO_EARLY")

    samples = [None] * 5
    previous = None
    for row in quotes:
        if not isinstance(row, Sequence) or not row or type(row[0]) is not int:
            return Continuation(False, "INVALID_BOOK")
        age = row[0] - entry_us
        if age >= 25 * M:
            break
        if len(row) != 10 or not _usable(row) or row[1] <= 0:
            return Continuation(False, "INVALID_BOOK")
        if previous is None:
            if age != 0:
                return Continuation(False, "MISSING_ENTRY")
        elif (
            not 0 < row[0] - previous[0] <= 2 * M
            or row[1] < previous[1]
            or tuple(row[2:4]) != tuple(previous[2:4])
        ):
            return Continuation(False, "BROKEN_SEQUENCE")
        if row[4] <= stop:
            return Continuation(False, "STOP_TOUCHED")
        if age >= 20 * M:
            samples[age // M - 20] = row
        previous = row

    if any(sample is None for sample in samples):
        return Continuation(False, "INCOMPLETE_WINDOW")
    if any(q[4] < 2 * paid - stop or q[6] < shares for q in samples):
        return Continuation(False, "INSUFFICIENT_SUPPORT")
    votes = sum(q[6] > q[7] for q in samples)
    bid_size, ask_size = samples[-1][6:8]
    if bid_size <= ask_size:
        return Continuation(False, "FINAL_BID_WEAK", votes)
    if votes >= 3:
        return Continuation(True, "PERSISTENT_BID", votes)
    if bid_size >= 2 * ask_size:
        return Continuation(True, "STRONG_FINAL_BID", votes)
    return Continuation(False, "TRANSIENT_BID", votes)
