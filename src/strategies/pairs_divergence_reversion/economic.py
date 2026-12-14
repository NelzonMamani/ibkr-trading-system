"""Offline divergence against independently supplied point-in-time economic references."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite


@dataclass(frozen=True)
class Quote:
    contract: str
    currency: str
    bid: float
    ask: float
    observed: datetime


@dataclass(frozen=True)
class EconomicTerms:
    family: str
    left: str
    right: str
    known_at: datetime
    effective_from: datetime
    expires_at: datetime
    right_units_per_left: float
    economic_rights_verified: bool


@dataclass(frozen=True)
class ETFReference:
    contract: str
    benchmark: str
    currency: str
    exposure_multiple: float
    nav_per_share: float
    observed: datetime


@dataclass(frozen=True)
class EconomicSignal:
    family: str
    left: str
    right: str
    left_side: str
    right_units_per_left: float
    net_basis_points: float


def _aware(v):
    return isinstance(v, datetime) and v.utcoffset() is not None


def _number(v):
    return type(v) in (float, int) and isfinite(v)


def _name(v):
    return isinstance(v, str) and bool(v.strip())


def _fresh(timestamp, now):
    return _aware(timestamp) and timedelta(0) <= now-timestamp <= timedelta(seconds=5)


def _quote(q, now):
    return (isinstance(q, Quote) and _name(q.contract) and _name(q.currency)
            and _number(q.bid) and _number(q.ask) and 0 < q.bid <= q.ask and _fresh(q.observed, now))


def economic_divergence(left, right, terms, *, as_of, costs_bps, minimum_net_bps, fx=None,
                        etf_references=()):
    """FX shows left-currency units per right currency; NAVs are synchronous estimates.

    Costs include estimated round-trip fees, borrow, dividends, conversions and exit
    crossing. Entry sides are already modeled. Hedge units are theoretical ratios.
    """
    if (not _aware(as_of) or not _quote(left, as_of) or not _quote(right, as_of)
            or not isinstance(terms, EconomicTerms) or left.contract == right.contract
            or (left.contract, right.contract) != (terms.left, terms.right)
            or not all(_aware(t) for t in (terms.known_at, terms.effective_from, terms.expires_at))
            or not max(terms.known_at, terms.effective_from) <= as_of < terms.expires_at
            or terms.economic_rights_verified is not True
            or not all(_number(v) for v in (terms.right_units_per_left, costs_bps, minimum_net_bps))
            or min(terms.right_units_per_left, minimum_net_bps) <= 0 or costs_bps < 0):
        return None
    ratio = terms.right_units_per_left
    if terms.family == "SAME_BENCHMARK_ETF_BASIS":
        if (len(etf_references) != 2 or not all(isinstance(r, ETFReference) for r in etf_references)
                or left.currency != right.currency or ratio != 1):
            return None
        a, b = etf_references
        if (not _name(a.benchmark) or a.benchmark != b.benchmark
                or a.observed != b.observed or not _fresh(a.observed, as_of)
                or any((r.contract, r.currency) != (q.contract, q.currency)
                       or not _number(r.exposure_multiple) or r.exposure_multiple != 1
                       or not _number(r.nav_per_share) or r.nav_per_share <= 0
                       for r, q in zip((a, b), (left, right)))):
            return None
        ratio = a.nav_per_share / b.nav_per_share
    elif terms.family not in ("SHARE_CLASS_PARITY", "ADR_LOCAL_PARITY") or etf_references:
        return None
    fx_bid = fx_ask = 1.0
    if left.currency != right.currency:
        if (not _quote(fx, as_of) or fx.contract != right.currency + "/" + left.currency
                or fx.currency != left.currency):
            return None
        fx_bid, fx_ask = fx.bid, fx.ask
    elif fx is not None:
        return None
    reference_bid = ratio * right.bid * fx_bid
    reference_ask = ratio * right.ask * fx_ask
    if not all(isfinite(x) and x > 0 for x in (reference_bid, reference_ask)):
        return None
    sell_left = (left.bid / reference_ask - 1) * 10000 - costs_bps
    buy_left = (reference_bid / left.ask - 1) * 10000 - costs_bps
    best = max(sell_left, buy_left)
    if not isfinite(best) or best < minimum_net_bps:
        return None
    return EconomicSignal(terms.family, terms.left, terms.right,
                          "SHORT" if sell_left > buy_left else "LONG", ratio, best)
