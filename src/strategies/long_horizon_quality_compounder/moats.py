"""Operational proxies for five competitive advantages. These are not analyst moat ratings."""
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite


@dataclass(frozen=True)
class MoatObservation:
    issuer_cik: int
    method: str
    period_end: date
    known_at: datetime
    source: str
    first: float
    second: float


@dataclass(frozen=True)
class CapitalHurdle:
    issuer_cik: int
    known_at: datetime
    source: str
    wacc: float


# Values are in the same operating segment and geographic market across years.
def _cost(unit_cost, peer_unit_cost):
    return 0 < unit_cost <= .9 * peer_unit_cost


def _switch(gross_revenue_retention, recurring_revenue_share):
    return .90 <= gross_revenue_retention <= 1 and .50 <= recurring_revenue_share <= 1


def _network(active_participant_growth, transactions_per_participant_growth):
    return active_participant_growth >= .10 and transactions_per_participant_growth >= .05


def _intangibles(protected_revenue_share, remaining_protection_years):
    return .5 <= protected_revenue_share <= 1 and remaining_protection_years >= 5


def _scale(utilisation, incremental_entrant_break_even_share):
    return .8 <= utilisation <= 1 and .5 <= incremental_entrant_break_even_share <= 1


_PROXIES = {"MOAT_COST_ADVANTAGE": _cost, "MOAT_SWITCHING_COSTS": _switch,
            "MOAT_NETWORK_EFFECT": _network, "MOAT_INTANGIBLE_ASSETS": _intangibles,
            "MOAT_EFFICIENT_SCALE": _scale}
METHODS = frozenset(_PROXIES)


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def qualified_moat(method, years, evidence, hurdle, *, issuer_cik, as_of):
    """Three annual ROIC spreads against the current dated hurdle, plus two annual KPI observations."""
    if (method not in METHODS or not _aware(as_of) or not isinstance(hurdle, CapitalHurdle)
            or hurdle.issuer_cik != issuer_cik or not _aware(hurdle.known_at)
            or not 0 <= (as_of-hurdle.known_at).total_seconds() <= 366*86400
            or not isinstance(hurdle.source, str) or not hurdle.source.strip()
            or not _number(hurdle.wacc) or not 0 < hurdle.wacc < 1 or len(years) < 4):
        return False
    for prior, current in zip(years[-4:-1], years[-3:]):
        a, b, earnings = prior.get("invested_capital"), current.get("invested_capital"), current.get("nopat")
        if not all(_number(v) and v > 0 for v in (a, b, earnings)):
            return False
        if earnings / ((a+b)/2) < hurdle.wacc + .03:
            return False
    observations = {}
    for item in evidence:
        if not isinstance(item, MoatObservation) or not _aware(item.known_at):
            return False
        if item.known_at > as_of or item.method != method or item.issuer_cik != issuer_cik:
            continue
        if (type(item.period_end) is not date or item.period_end > item.known_at.date()
                or not isinstance(item.source, str) or not item.source.strip()
                or not _number(item.first) or not _number(item.second)):
            return False
        if item.period_end in observations and observations[item.period_end] != item:
            return False
        observations[item.period_end] = item
    latest = sorted(observations)[-2:]
    if len(latest) != 2 or not 335 <= (latest[1]-latest[0]).days <= 395:
        return False
    if not 0 <= (as_of.date()-latest[-1]).days <= 460:
        return False
    return all(_PROXIES[method](observations[d].first, observations[d].second) for d in latest)
