"""Estimate round-trip friction from the decision book. All prices are cents."""

from dataclasses import dataclass

from .selection import M, link, state_at

CASH = 200_000


def fee100(n, price):
    """One-side model costs in 0.01 cent increments. Price is cents."""
    return min(abs(n) * price, max(10000, 50 * abs(n)))


def adverse(price, extra):
    """The 10bp constant dominates the volume term (0.1 * 0.025**2)."""
    return max(1, (price + 999) // 1000) + extra


def net100(n, paid, sold):
    return 100 * n * (sold - paid) - fee100(n, paid) - fee100(n, sold)


def offer(s, budget, pad, extra):
    if not (
        type(pad) is int
        and 1 <= pad <= 4
        and type(extra) is int
        and extra >= 0
        and type(budget) is int
        and 0 <= budget <= CASH
    ):
        raise ValueError("invalid cash or cost assumptions")
    budget = min(budget, 18500)
    limit = s.ask + pad
    stop = int(s.low)
    paid = limit + adverse(limit, extra)
    sold = max(1, stop - adverse(stop, extra))
    top = min(budget // limit, min(s.ask_qty, s.bid_qty) // 20)
    for n in range(top, 0, -1):
        reserve = n * paid + (fee100(n, paid) + 99) // 100
        if reserve <= budget and net100(n, paid, sold) >= -20000:
            return n, limit, stop, 3 * paid - 2 * stop, reserve
    return None


@dataclass(frozen=True)
class Mark:
    bid: int
    ask: int
    bid_qty: int
    ask_qty: int
    low: int
    now: int


def mark_at(q, j, t):
    """Compute the observed stop reference from the continuous ten-second prefix."""
    if not state_at(q, j, t):
        raise ValueError("invalid decision quote")
    current = q[j]
    lo = j
    while lo and q[lo - 1][0] >= t - 10 * M and link(q, lo):
        lo -= 1
    return Mark(*current[4:8], min(x[4] for x in q[lo : j + 1]) - 1, t)


def _projected_net(plan, raw_bid):
    """Net after modeled friction at the worst allowed purchase limit.

    The plan's second field is the unadjusted buy limit, not the paid price.
    The entry and exit both use the same fixed two-cent stress as offer().
    This is a price-room estimate, not evidence of a fill or a forecast.
    """
    n, limit, *_ = plan
    paid = limit + adverse(limit, 2)
    sold = max(1, raw_bid - adverse(raw_bid, 2))
    return net100(n, paid, sold)


def budget(mark, rise, maximum=4):
    # A repeat of the observed rise from the current bid must be enough
    # to sell at a net profit even if the buy takes all available headroom.
    # Fixed design stress works identically in every cost sensitivity.
    if not 1 <= maximum <= 4 or rise < 0:
        raise ValueError("invalid inputs")
    future = mark.bid + rise
    for pad in range(maximum, 0, -1):
        plan = offer(mark, CASH, pad, 2)
        if plan and _projected_net(plan, future) > 0:
            return pad
    return 0


def breakeven(mark, pad):
    plan = offer(mark, CASH, pad, 2)
    if not plan:
        return None
    for rise in range(1, 201):
        nxt = mark.bid + rise
        if _projected_net(plan, nxt) > 0:
            return rise
    raise AssertionError("unusual cost")
