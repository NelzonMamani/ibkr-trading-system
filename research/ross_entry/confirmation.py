"""Offline entry timing on one contract's receipt-ordered quote tape.

Use normalized quote rows from selection.py, UTC microseconds, integer cents
and share counts. The caller supplies an already qualified, sized, capped
plan. Eligibility is an earliest clock bound, never a simulated fill.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from operator import itemgetter

from .reentry import _usable
from .selection import M


_STEP = M // 4
_AGE_FLOOR = M // 8
_RECEIPT = itemgetter(0)


@dataclass(frozen=True)
class Pressure:
    """Quarter-second observations, including repeat views of a fresh book."""

    samples: int
    updates: int
    rise: int
    pullback: int
    widest: int
    width: int
    mean_bid_share: float

    @property
    def enough_history(self) -> bool:
        return self.samples >= 7 and self.updates >= 3


@dataclass(frozen=True)
class Confirmation:
    """Pressure flags are diagnostics, independent of the timing decision."""

    reason: str
    eligible_at: int | None
    expires_at: int
    held: bool
    pressure_veto: bool = False
    mixed_veto: bool = False

    def in_window(self, receipt: int, source: int) -> bool:
        """Require both clocks. Price, size and chain checks still apply."""
        return (
            self.eligible_at is not None
            and type(receipt) is int and type(source) is int
            and self.eligible_at <= source <= receipt <= self.expires_at
            and receipt - source <= 2 * M
        )


def _book(row):
    return isinstance(row, Sequence) and len(row) == 10 and _usable(row) and row[1] > 0


def _as_of(quotes, at, end):
    i = bisect_right(quotes, at, hi=end, key=_RECEIPT) - 1
    if i < 0:
        return None
    row = quotes[i]
    if (
        (i and quotes[i - 1][0] == row[0])
        or not _book(row)
        or at - row[0] > M // 2
        or at - row[1] > 2 * M
    ):
        return None
    return row


def pressure(quotes, at: int) -> Pressure | None:
    """Sample the last three seconds through the decision inclusively.

    Invalid, tied, stale or replaced books leave holes. They never expose
    an older quote at the same sample. A missing decision book fails closed.
    """
    if type(at) is not int or at <= 0:
        raise ValueError("invalid decision time")
    end = bisect_right(quotes, at, key=_RECEIPT)
    latest = _as_of(quotes, at, end)
    if latest is None:
        return None
    samples = []
    for stamp in range(at - 3 * M, at + 1, _STEP):
        row = _as_of(quotes, stamp, end)
        if row is not None and tuple(row[2:4]) == tuple(latest[2:4]):
            samples.append(row)
    bids = [row[4] for row in samples]
    return Pressure(
        samples=len(samples),
        updates=len({row[0] for row in samples}),
        rise=latest[4] - min(bids),
        pullback=max(bids) - latest[4],
        widest=max(row[5] - row[4] for row in samples),
        width=latest[5] - latest[4],
        mean_bid_share=sum(row[6] / (row[6] + row[7]) for row in samples) / len(samples),
    )


def _refresh(quotes, start, end, shares, stop):
    original = previous = quotes[start - 1]
    for index in range(start, len(quotes)):
        row = quotes[index]
        if row[0] > end:
            break
        if not _book(row):
            return "BOOK"
        if (
            row[0] <= previous[0] or row[1] < previous[1]
            or tuple(row[2:4]) != tuple(original[2:4])
        ):
            return "CHAIN"
        if row[4] <= stop:
            return "STOP"
        previous = row
    if previous is original or end - previous[1] > 2 * M:
        return "STALE"
    if previous[4] < original[4]:
        return "FADE"
    if (
        previous[5] - previous[4] > original[5] - original[4]
        or min(previous[6:8]) < 20 * shares
    ):
        return "LIQUIDITY"
    return "CONFIRMED"


def confirm_entry(
    quotes, at: int, *, shares: int, stop: int, allowance: int,
    first_only: bool = True, latency_us: int = M // 2,
) -> Confirmation:
    """Review a plan at its original time, optionally requiring a new book.

    allowance is the existing maximum premium over the original ask. An
    immediate order on an old, lagged or retracing book may need 250 ms of
    observation. Charge all route latency after that observation, without
    extending the three-second slot. Call on a replay containing the full
    observation period before treating a confirmation as final.
    """
    if (
        any(type(v) is not int for v in (at, shares, stop, allowance, latency_us))
        or type(first_only) is not bool or min(at, shares, stop) <= 0
        or allowance < 0 or latency_us < M // 2
    ):
        raise ValueError("invalid plan")
    expiry = at + 3 * M
    book = pressure(quotes, at)
    if book is None:
        return Confirmation("DECISION", None, expiry, False)
    start = bisect_right(quotes, at, key=_RECEIPT)
    original = quotes[start - 1]
    if stop >= original[4] or min(original[6:8]) < 20 * shares:
        return Confirmation("DECISION", None, expiry, False)
    retracing = book.enough_history and book.pullback > 0
    pressure_veto = (
        first_only and allowance > 1 and retracing
        and 100 * (original[5] - stop) > 2 * original[5]
    )
    mixed_veto = pressure_veto and book.rise > 0 and book.mean_bid_share < 0.5
    held = (
        first_only and at - original[0] >= _AGE_FLOOR
        and (
            original[0] - original[1] > M
            or (retracing and book.widest > book.width + allowance)
        )
    )
    submit = at + (_STEP if held else 0)
    reason = _refresh(quotes, start, submit, shares, stop) if held else "UNCHANGED"
    earliest = submit + latency_us
    eligible = None
    if reason in ("UNCHANGED", "CONFIRMED"):
        if earliest > expiry:
            reason = "EXPIRED"
        else:
            eligible = earliest
    return Confirmation(reason, eligible, expiry, held, pressure_veto, mixed_veto)
