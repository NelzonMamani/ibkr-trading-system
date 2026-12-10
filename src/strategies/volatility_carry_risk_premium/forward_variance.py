"""Research settlement for an uncapped, common-payment-date forward variance calendar.

All strikes/forecasts are annualized decimal VARIANCE (0.04 is 20% vol squared).
The observation schedule contains close fixing times including the starting close.
Calendar matching permits unequal spacing over nontrading days. Counts drive weighting.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite, log


FORWARD_VARIANCE_CALENDAR = "FORWARD_VARIANCE_CALENDAR"


@dataclass(frozen=True)
class VarianceTerm:
    underlying: str
    observed: datetime
    fixings: tuple[datetime, ...]
    payment_date: datetime
    bid_variance: float
    ask_variance: float
    annualization: int = 252
    convention: str = "UNCAPPED_CLOSE_LOG_RETURN_USD"


@dataclass(frozen=True)
class ForwardForecast:
    underlying: str
    as_of: datetime
    fixings: tuple[datetime, ...]
    annualized_variance: float
    annualization: int = 252


@dataclass(frozen=True)
class ForwardVarianceTrade:
    underlying: str
    decided_at: datetime
    fixings: tuple[datetime, ...]
    payment_date: datetime
    annualization: int
    sold_forward_strike: float
    long_near_notional: float
    short_far_notional: float  # signed
    forward_notional: float
    fees: float


def _aware(d):
    return isinstance(d, datetime) and d.utcoffset() is not None


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def _valid(term, now):
    return (isinstance(term, VarianceTerm) and isinstance(term.underlying, str) and term.underlying.strip()
            and _aware(term.observed) and timedelta(0) <= now-term.observed <= timedelta(minutes=1)
            and isinstance(term.fixings, tuple) and len(term.fixings) >= 2
            and all(_aware(d) for d in term.fixings) and tuple(sorted(set(term.fixings))) == term.fixings
            and now <= term.fixings[0] and _aware(term.payment_date) and term.payment_date >= term.fixings[-1]
            and term.convention == "UNCAPPED_CLOSE_LOG_RETURN_USD"
            and type(term.annualization) is int and term.annualization > 0
            and _number(term.bid_variance) and _number(term.ask_variance)
            and 0 < term.bid_variance <= term.ask_variance)


def sell_forward_variance(near: VarianceTerm, far: VarianceTerm, forecast: ForwardForecast,
                          now: datetime, *, forward_notional: float, fees: float,
                          minimum_net_premium: float) -> ForwardVarianceTrade | None:
    if (not _aware(now) or not _valid(near, now) or not _valid(far, now)
            or near.underlying != far.underlying or near.annualization != far.annualization
            or near.payment_date != far.payment_date or len(near.fixings) >= len(far.fixings)
            or far.fixings[:len(near.fixings)] != near.fixings
            or not isinstance(forecast, ForwardForecast) or not _aware(forecast.as_of)
            or forecast.as_of > now or forecast.underlying != far.underlying
            or forecast.annualization != far.annualization or not _number(forecast.annualized_variance)
            or forecast.annualized_variance < 0 or forecast.fixings != far.fixings[len(near.fixings)-1:]
            or not _number(forward_notional) or forward_notional <= 0 or not _number(fees) or fees < 0
            or not _number(minimum_net_premium) or minimum_net_premium <= 0):
        return None
    n, m = len(near.fixings)-1, len(far.fixings)-1
    strike = (m * far.bid_variance - n * near.ask_variance) / (m-n)
    if (strike - forecast.annualized_variance) * forward_notional - fees < minimum_net_premium:
        return None
    return ForwardVarianceTrade(near.underlying, now, forecast.fixings, near.payment_date,
                                near.annualization, strike, forward_notional*n/(m-n),
                                -forward_notional*m/(m-n), forward_notional, fees)


def settle_forward_variance(trade: ForwardVarianceTrade, underlying: str,
                            fixings: tuple[tuple[datetime, float], ...], as_of: datetime) -> float | None:
    if (not _aware(as_of) or as_of < trade.payment_date or trade.underlying != underlying
            or tuple(t for t, _ in fixings) != trade.fixings
            or any(not _number(p) or p <= 0 for _, p in fixings)):
        return None
    logs = [log(right) - log(left) for (_, left), (_, right) in zip(fixings, fixings[1:])]
    realized = sum(r*r for r in logs) * trade.annualization / len(logs)
    return trade.forward_notional * (trade.sold_forward_strike - realized) - trade.fees
