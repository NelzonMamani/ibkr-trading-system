"""Offline, normalized variance-swap research. Variances are annual decimal squared.

One notional unit is cash per unit of annual decimal variance. A strike of 20
vol points is entered as 0.20**2. The caller supplies qualified bilateral swap
quotes and forecasts for the same observation schedule. No equity order is built.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import fsum, isclose, isfinite, sqrt


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _number(value):
    return type(value) in (float, int) and isfinite(value)


@dataclass(frozen=True)
class VarianceQuote:
    symbol: str
    start: datetime
    end: datetime
    schedule_id: str
    available_at: datetime
    bid_variance: float
    ask_variance: float
    forecast_variance: float
    forecast_at: datetime

    def valid(self, now, max_age):
        return (
            isinstance(self.symbol, str) and bool(self.symbol.strip())
            and isinstance(self.schedule_id, str) and bool(self.schedule_id.strip())
            and all(_aware(v) for v in (self.start, self.end, self.available_at, self.forecast_at, now))
            and self.available_at <= now <= self.start < self.end
            and self.forecast_at <= now
            and isinstance(max_age, timedelta) and max_age > timedelta(0)
            and max(now - self.available_at, now - self.forecast_at) <= max_age
            and all(_number(v) for v in (self.bid_variance, self.ask_variance, self.forecast_variance))
            and 0 < self.bid_variance <= self.ask_variance and self.forecast_variance > 0
        )


@dataclass(frozen=True)
class VarianceSettlement:
    symbol: str
    start: datetime
    end: datetime
    schedule_id: str
    available_at: datetime
    realized_variance: float


@dataclass(frozen=True)
class VarianceLeg:
    quote: VarianceQuote
    signed_notional: float

    @property
    def strike(self):
        return self.quote.ask_variance if self.signed_notional > 0 else self.quote.bid_variance


@dataclass(frozen=True)
class VarianceResearch:
    setup: str
    legs: tuple[VarianceLeg, ...]
    forecast_net_cash: float
    costs: float
    implied_correlation: float | None = None
    forecast_correlation: float | None = None

    def settlement_cash(self, settlements, now):
        """One final receipt per leg, on the entry schedule, available by now."""
        if not _aware(now):
            return None
        rows = {}
        for row in settlements:
            if not isinstance(row, VarianceSettlement) or row.symbol in rows:
                return None
            rows[row.symbol] = row
        if set(rows) != {leg.quote.symbol for leg in self.legs}:
            return None
        cash = []
        for leg in self.legs:
            q = leg.quote
            s = rows[q.symbol]
            if ((s.start, s.end, s.schedule_id) != (q.start, q.end, q.schedule_id)
                    or not _aware(s.available_at) or not q.end <= s.available_at <= now
                    or not _number(s.realized_variance) or s.realized_variance < 0):
                return None
            cash.append(leg.signed_notional * (s.realized_variance - leg.strike))
        return fsum(cash) - self.costs


def _budget(notional, costs):
    return _number(notional) and notional > 0 and _number(costs) and costs >= 0


def short_variance(quote, now, *, notional, costs, max_age):
    """Sell variance only when executable bid exceeds forecast after total costs."""
    if not isinstance(quote, VarianceQuote) or not quote.valid(now, max_age) or not _budget(notional, costs):
        return None
    net = notional * (quote.bid_variance - quote.forecast_variance) - costs
    if net <= 0 or isclose(net, 0, abs_tol=1e-10):
        return None
    return VarianceResearch("SHORT_VARIANCE_SWAP", (VarianceLeg(quote, -notional),), net, costs)


def _correlation(index_variance, variances, weights):
    individual = fsum(w*w*v for w, v in zip(weights, variances))
    pair_terms = fsum(2*w*weights[j]*sqrt(v*variances[j]) for i, (w, v) in
                      enumerate(zip(weights, variances)) for j in range(i))
    if pair_terms <= 0:
        return None
    rho = (index_variance - individual) / pair_terms
    return rho if -1 <= rho <= 1 else None


def long_dispersion(index, constituents, now, *, notional, costs, max_age, weight_asof, basket_symbols):
    """Sell index variance, buy member variance with weight-scaled notionals.

    basket_symbols must be the full intended point-in-time basket. Require both
    forecast net carry and an implied average correlation above forecast. The
    correlation calculation uses mid variances; the payoff uses executable sides.
    """
    if (not _budget(notional, costs) or not isinstance(index, VarianceQuote)
            or not index.valid(now, max_age) or not _aware(weight_asof) or weight_asof > now):
        return None
    constituents = tuple(constituents)
    if len(constituents) < 2:
        return None
    weights = []
    quotes = []
    for weight, q in constituents:
        if (not _number(weight) or not 0 < weight < 1 or not isinstance(q, VarianceQuote)
                or not q.valid(now, max_age)
                or (q.start, q.end, q.schedule_id) != (index.start, index.end, index.schedule_id)):
            return None
        weights.append(weight)
        quotes.append(q)
    symbols = [q.symbol for q in quotes]
    if (set(symbols) != set(basket_symbols) or len(set(symbols)) != len(symbols)
            or index.symbol in symbols or not isclose(fsum(weights), 1.0, abs_tol=1e-10, rel_tol=0)):
        return None
    implied = _correlation((index.bid_variance + index.ask_variance) / 2,
                           [(q.bid_variance + q.ask_variance) / 2 for q in quotes], weights)
    forecast = _correlation(index.forecast_variance, [q.forecast_variance for q in quotes], weights)
    if implied is None or forecast is None or implied <= forecast:
        return None
    legs = (VarianceLeg(index, -notional),) + tuple(VarianceLeg(q, w*notional) for q, w in zip(quotes, weights))
    net = fsum(leg.signed_notional*(leg.quote.forecast_variance-leg.strike) for leg in legs) - costs
    if net <= 0 or isclose(net, 0, abs_tol=1e-10):
        return None
    return VarianceResearch("LONG_DISPERSION_SHORT_INDEX_CORRELATION", legs, net, costs, implied, forecast)
