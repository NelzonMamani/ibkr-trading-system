"""Research replay only for standard monthly CFE VX futures. All prices are VX points.

Uses an externally supplied monthly listing and session roll calendar known at observation.
A model mark is not a broker fill. The roll basket rounds its second-month target down
to whole contracts. Its results are consequently distinct from an inverse index.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import floor, isfinite


VX_FRONT_CONTANGO = "VX_FRONT_CONTANGO"
VX_ROLLING_CONTANGO = "VX_ROLLING_CONTANGO"
VX_MULTIPLIER = 1000


@dataclass(frozen=True)
class VxQuote:
    contract_id: int
    expiry: datetime
    timestamp: datetime
    bid: float
    ask: float
    root: str = "VX"
    venue: str = "CFE"
    monthly: bool = True
    multiplier: int = VX_MULTIPLIER


@dataclass(frozen=True)
class VxCurve:
    front: VxQuote
    second: VxQuote
    listing_as_of: datetime
    # The first two unexpired standard monthly contracts in the observed listing.
    listed_contract_ids: tuple[int, int]
    roll_as_of: datetime
    roll_sessions: tuple[date, ...]


@dataclass(frozen=True)
class VxAllocation:
    timestamp: datetime
    family: str
    legs: tuple[tuple[int, int], ...]  # signed quantities
    executable_curve_points: float
    reason: str


@dataclass(frozen=True)
class VxLedger:
    cash_pnl: float
    positions: tuple[tuple[int, int], ...]
    previous_marks: tuple[tuple[int, float], ...]
    timestamp: datetime | None = None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _positive(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def _valid_quote(quote, now):
    return (isinstance(quote, VxQuote) and type(quote.contract_id) is int and quote.contract_id > 0
            and quote.root == "VX" and quote.venue == "CFE" and quote.monthly is True
            and quote.multiplier == VX_MULTIPLIER and _aware(quote.expiry) and quote.expiry > now
            and _aware(quote.timestamp) and timedelta(0) <= now - quote.timestamp <= timedelta(seconds=60)
            and _positive(quote.bid) and _positive(quote.ask) and quote.bid <= quote.ask)


def allocate_vx(family: str, curve: VxCurve, now: datetime, contracts: int, *,
                minimum_curve_points: float, max_spread_points: float) -> VxAllocation | None:
    """Return independent model targets. Zero legs requests a flat allocation on inversion."""
    if (family not in (VX_FRONT_CONTANGO, VX_ROLLING_CONTANGO) or not _aware(now)
            or not isinstance(curve, VxCurve) or type(contracts) is not int or contracts < 1
            or not _positive(minimum_curve_points) or not _positive(max_spread_points)):
        return None
    front, second = curve.front, curve.second
    if (not all(_valid_quote(q, now) for q in (front, second))
            or not _aware(curve.listing_as_of) or curve.listing_as_of > now
            or curve.listed_contract_ids != (front.contract_id, second.contract_id)
            or front.contract_id == second.contract_id
            or 12 * (second.expiry.year - front.expiry.year) + second.expiry.month - front.expiry.month != 1
            or max(q.ask - q.bid for q in (front, second)) > max_spread_points):
        return None
    curve_points = second.bid - front.ask
    if curve_points < minimum_curve_points:
        return VxAllocation(now, family, (), curve_points, "CURVE_FLAT_OR_INVERTED")
    second_lots = 0
    if family == VX_ROLLING_CONTANGO:
        days = curve.roll_sessions
        if (not isinstance(days, tuple) or len(days) < 2 or not all(type(d) is date for d in days)
                or any(d.weekday() > 4 for d in days) or tuple(sorted(set(days))) != days
                or not _aware(curve.roll_as_of) or curve.roll_as_of > now
                or now.date() not in days or days[-1] >= front.expiry.date()):
            return None
        second_lots = floor(contracts * days.index(now.date()) / (len(days) - 1))
    targets = ((front.contract_id, second_lots - contracts), (second.contract_id, -second_lots))
    return VxAllocation(now, family, tuple(v for v in targets if v[1]), curve_points, "CONTANGO")


def mark_and_rebalance_vx(ledger: VxLedger, target: VxAllocation, quotes: tuple[VxQuote, ...],
                          commission_per_contract: float) -> VxLedger | None:
    """Mark old holdings at mid, cross bid/ask for each quantity change, and debit costs."""
    now = target.timestamp
    if (not _aware(now) or target.family not in (VX_FRONT_CONTANGO, VX_ROLLING_CONTANGO)
            or (ledger.timestamp is not None and (not _aware(ledger.timestamp) or ledger.timestamp >= now))
            or type(commission_per_contract) not in (int, float)
            or not isfinite(commission_per_contract) or commission_per_contract < 0
            or not isfinite(ledger.cash_pnl) or not all(_valid_quote(q, now) for q in quotes)):
        return None
    prices = {q.contract_id: q for q in quotes}
    old, wanted, marks = dict(ledger.positions), dict(target.legs), dict(ledger.previous_marks)
    if (len(prices) != len(quotes) or len(old) != len(ledger.positions)
            or len(wanted) != len(target.legs) or len(marks) != len(ledger.previous_marks)
            or set(marks) != set(old) or not all(_positive(m) for m in marks.values())
            or any(type(n) is not int or n >= 0 for n in (*old.values(), *wanted.values()))
            or not (old.keys() | wanted.keys()) <= prices.keys()):
        return None
    pnl = ledger.cash_pnl
    new_marks = []
    for key in sorted(old.keys() | wanted.keys()):
        q = prices[key]
        mid = (q.ask + q.bid) / 2
        held = old.get(key, 0)
        if held:
            pnl += held * VX_MULTIPLIER * (mid - marks[key])
        delta = wanted.get(key, 0) - held
        pnl -= abs(delta) * ((q.ask - q.bid) * VX_MULTIPLIER / 2 + commission_per_contract)
        if key in wanted:
            new_marks.append((key, mid))
    return VxLedger(pnl, target.legs, tuple(new_marks), now)
