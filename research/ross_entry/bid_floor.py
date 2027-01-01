"""Downside price scenario from a single instrument's sampled bid history."""

from collections.abc import Sequence
from itertools import islice


def estimate_bid_floor(bids_cents: Sequence[int], spread_cents: int) -> int | None:
    """Estimate a lower bid in integer cents, with no execution assumptions.

    Pass only the observations available at the decision, oldest first, ending
    with the current bid. Use one sample per half-second interval. Reset the
    history on an instrument or feed change or a sampling gap over one second.
    The caller owns those time and identity checks.

    Blend the current spread with the largest decline over two sample steps.
    Round the allowance up to the next whole cent. The result is a downside
    scenario. It has no guaranteed coverage. Return None with fewer than
    five samples or a nonpositive estimate. Only the last 13 bids are used.
    """
    if type(spread_cents) is not int or spread_cents <= 0:
        raise ValueError("spread must be a positive integer number of cents")
    if not isinstance(bids_cents, Sequence) or isinstance(bids_cents, (str, bytes, bytearray)):
        raise ValueError("supply bids in chronological order")
    recent = tuple(islice(reversed(bids_cents), 13))[::-1]
    if any(type(bid) is not int or bid <= 0 for bid in recent):
        raise ValueError("bids must be positive integer numbers of cents")
    if len(recent) < 5:
        return None
    drop = max(0, max(earlier - later for earlier, later in zip(recent, recent[2:])))
    allowance = (spread_cents + drop + 1) // 2
    floor = recent[-1] - allowance
    return floor if floor > 0 else None
