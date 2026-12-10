"""One fixed-size USD stock pair evaluated at synchronized hypothetical quote fills."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite


@dataclass(frozen=True)
class LegQuote:
    con_id: int
    stamp: datetime
    bid: float
    ask: float
    bid_size: int  # shares
    ask_size: int


@dataclass(frozen=True)
class ShortLocate:
    con_id: int
    observed: datetime
    valid_until: datetime
    shares: int
    annual_rate: float  # entry-notional ACT/365 simple estimate


@dataclass(frozen=True)
class PairFill:
    con_id: int
    shares: int  # signed
    price: float


@dataclass(frozen=True)
class OpenPair:
    opened: datetime
    left: PairFill
    right: PairFill
    locate: ShortLocate
    entry_fees: float
    fee_per_share: float


@dataclass(frozen=True)
class ClosedPair:
    closed: datetime
    left_pnl: float
    right_pnl: float
    commissions: float
    borrow: float
    net_pnl: float


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _finite(value):
    return type(value) in (float, int) and isfinite(value)


def _fill(quote, shares, clock):
    if (not isinstance(quote, LegQuote) or type(quote.con_id) is not int or quote.con_id <= 0
            or not _aware(quote.stamp) or not _aware(clock)
            or not timedelta(0) <= clock - quote.stamp <= timedelta(seconds=2)
            or not all(_finite(v) for v in (quote.bid, quote.ask)) or not 0 < quote.bid <= quote.ask
            or type(shares) is not int or not shares
            or any(type(n) is not int or n < 0 for n in (quote.bid_size, quote.ask_size))):
        return None
    depth, price = (quote.ask_size, quote.ask) if shares > 0 else (quote.bid_size, quote.bid)
    return PairFill(quote.con_id, shares, price) if abs(shares) <= depth else None


def open_pair(left, right, *, left_shares, right_shares, as_of, locate, fee_per_share):
    """Both legs must cross contemporaneous displayed liquidity. No partial-fill simulation."""
    a, b = _fill(left, left_shares, as_of), _fill(right, right_shares, as_of)
    if (a is None or b is None or a.con_id == b.con_id or a.shares * b.shares >= 0
            or abs(left.stamp-right.stamp) > timedelta(seconds=1)
            or not _finite(fee_per_share) or fee_per_share < 0):
        return None
    short = a if a.shares < 0 else b
    if (not isinstance(locate, ShortLocate) or locate.con_id != short.con_id
            or not _aware(locate.observed) or not _aware(locate.valid_until)
            or not locate.observed <= as_of < locate.valid_until
            or type(locate.shares) is not int or locate.shares < -short.shares
            or not _finite(locate.annual_rate) or locate.annual_rate < 0):
        return None
    fees = fee_per_share * (abs(a.shares) + abs(b.shares))
    return OpenPair(as_of, a, b, locate, fees, fee_per_share)


def close_pair(position, left, right, *, as_of):
    """Model the whole unwind. An unavailable leg leaves the original position outstanding."""
    if not isinstance(position, OpenPair) or not _aware(as_of) or as_of <= position.opened:
        return None
    a = _fill(left, -position.left.shares, as_of)
    b = _fill(right, -position.right.shares, as_of)
    if (a is None or b is None or a.con_id != position.left.con_id or b.con_id != position.right.con_id
            or min(left.stamp, right.stamp) <= position.opened
            or abs(left.stamp-right.stamp) > timedelta(seconds=1)):
        return None
    x = position.left.shares * (a.price - position.left.price)
    y = position.right.shares * (b.price - position.right.price)
    short = position.left if position.left.shares < 0 else position.right
    years = (as_of-position.opened).total_seconds() / (365 * 86400)
    borrow = abs(short.shares) * short.price * position.locate.annual_rate * years
    fees = position.entry_fees + position.fee_per_share * (abs(a.shares) + abs(b.shares))
    return ClosedPair(as_of, x, y, fees, borrow, x + y - fees - borrow)


def exit_reason(*, entry_score, score, convergence_band, adverse_limit, relationship_intact,
                short_available, elapsed, maximum_hold):
    """Scores must use the same frozen orientation. A cross through zero counts as convergence."""
    if (not all(_finite(x) for x in (entry_score, score, convergence_band, adverse_limit))
            or not 0 <= convergence_band < abs(entry_score) < adverse_limit
            or not isinstance(elapsed, timedelta) or not isinstance(maximum_hold, timedelta)
            or elapsed < timedelta(0) or maximum_hold <= timedelta(0)
            or type(short_available) is not bool or type(relationship_intact) is not bool):
        raise ValueError("invalid pair management inputs")
    if not short_available:
        return "BORROW_RECALL"
    if not relationship_intact:
        return "RELATIONSHIP_BREAK"
    oriented = score if entry_score > 0 else -score
    if oriented >= adverse_limit:
        return "ADVERSE_SPREAD"
    if oriented <= convergence_band:
        return "CONVERGENCE"
    if elapsed >= maximum_hold:
        return "TIME_LIMIT"
    return None


def open_from_setup(setup, left, right, *, left_lots, right_lots, as_of, locate, fee_per_share):
    """Bind the simulated entry to its measured setup and externally supplied whole-share sizing."""
    from .setup_replay import PairSetup

    if (not isinstance(setup, PairSetup) or not isinstance(left, LegQuote) or not isinstance(right, LegQuote)
            or (left.con_id, right.con_id) != (setup.left_con_id, setup.right_con_id)
            or not all(_aware(t) for t in (left.stamp, right.stamp, setup.outcome_known_at, as_of))
            or min(left.stamp, right.stamp) < setup.outcome_known_at or as_of < setup.outcome_known_at
            or any(type(n) is not int or n <= 0 for n in (left_lots, right_lots))):
        return None
    if setup.direction == "LONG_LEFT_SHORT_RIGHT":
        right_lots = -right_lots
    elif setup.direction == "SHORT_LEFT_LONG_RIGHT":
        left_lots = -left_lots
    else:
        return None
    return open_pair(left, right, left_shares=left_lots, right_shares=right_lots,
                     as_of=as_of, locate=locate, fee_per_share=fee_per_share)
