"""Post-decision quote audit only. No outcome is passed into the detectors."""

from bisect import bisect_right

from .costs import adverse, mark_at
from .selection import M, state_at


def entry_support(signal, quotes):
    """Find the first supported ask under the two-cent stress assumption.

    Return a reason and optional receipt, never an order or a simulated sale.
    Both the receipt and the start of its recorded source second must be
    at least 500 ms after the decision. Never shop for a later cheaper ask.
    """
    t = signal.at
    if signal.reason != "COVERED" or signal.shares <= 0:
        return "ABSTAIN", None
    j = bisect_right(quotes, t, key=lambda v: v[0]) - 1
    if not state_at(quotes, j, t) or tuple(quotes[j][4:6]) != (signal.bid, signal.ask):
        return "BOOK_MISMATCH", None
    stop = mark_at(quotes, j, t).low
    for k in range(j + 1, len(quotes)):
        x = quotes[k]
        prev = quotes[k - 1]
        if x[0] > t + 3 * M:
            return "TIMEOUT", None
        if not (
            x[8] is True
            and 0 < x[4] < x[5]
            and min(x[6:8]) > 0
            and 0 < x[0] - prev[0] <= 2 * M
            and x[2:4] == prev[2:4]
            and x[1] >= prev[1]
            and x[1] % M == 0
            and 0 <= x[0] - x[1] <= 2 * M
        ):
            return "BROKEN", None
        if k + 1 < len(quotes) and quotes[k + 1][0] == x[0]:
            return "AMBIGUOUS", None
        if x[4] <= stop:
            return "STOP", None
        if x[1] < t + M // 2:
            continue
        if x[7] < signal.shares:
            return "SIZE", None
        if x[5] + adverse(x[5], 2) > signal.ask + signal.allowance:
            return "ABOVE_CAP", None
        return "SUPPORTED", x[0]
    return "END", None
