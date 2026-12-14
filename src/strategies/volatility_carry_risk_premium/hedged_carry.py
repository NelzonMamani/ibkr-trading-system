"""Offline one-contract European-style short straddle with discrete stock hedges.

The path is a single, pre-expiry, intraday observation interval. All option values
are per share. This model excludes dividends, funding, borrow, and assignment.
"""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class StraddleMark:
    underlying: str
    expiry: datetime
    strike: float
    multiplier: int
    observed: datetime
    stock_bid: float
    stock_ask: float
    call_bid: float
    call_ask: float
    put_bid: float
    put_ask: float
    call_delta: float
    put_delta: float


@dataclass(frozen=True)
class HedgeOutcome:
    option_pnl: float
    stock_pnl: float
    fees: float
    net_pnl: float
    share_turnover: int


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _valid(mark):
    quotes = ((mark.stock_bid, mark.stock_ask), (mark.call_bid, mark.call_ask),
              (mark.put_bid, mark.put_ask))
    return (isinstance(mark.underlying, str) and bool(mark.underlying.strip())
            and _aware(mark.observed) and _aware(mark.expiry) and mark.observed < mark.expiry
            and type(mark.multiplier) is int and mark.multiplier > 0
            and _number(mark.strike) and mark.strike > 0
            and all(_number(bid) and _number(ask) and 0 < bid <= ask for bid, ask in quotes)
            and _number(mark.call_delta) and 0 <= mark.call_delta <= 1
            and _number(mark.put_delta) and -1 <= mark.put_delta <= 0)


def replay_hedged_straddle(marks, *, fee_per_contract, fee_per_share):
    """Mark a prior decision to sell one call and one put, using executable sides."""
    marks = tuple(marks)
    if len(marks) < 2 or not all(isinstance(m, StraddleMark) and _valid(m) for m in marks):
        raise ValueError("valid entry and exit marks required")
    if not all(_number(v) and v >= 0 for v in (fee_per_contract, fee_per_share)):
        raise ValueError("invalid cost")
    first, last = marks[0], marks[-1]
    contract = (first.underlying, first.expiry, first.strike, first.multiplier)
    ny = ZoneInfo("America/New_York")
    stock_cash, shares_held, turnover = 0.0, 0, 0
    for i, mark in enumerate(marks):
        if (mark.underlying, mark.expiry, mark.strike, mark.multiplier) != contract:
            raise ValueError("contract changed")
        if (i and mark.observed <= marks[i-1].observed
                or mark.observed.astimezone(ny).date() != first.observed.astimezone(ny).date()):
            raise ValueError("expected chronological intraday marks")
        target = 0 if i == len(marks)-1 else round((mark.call_delta + mark.put_delta) * mark.multiplier)
        trade = target - shares_held
        stock_cash -= trade * (mark.stock_ask if trade > 0 else mark.stock_bid)
        turnover += abs(trade)
        shares_held = target
    option_pnl = ((first.call_bid + first.put_bid) - (last.call_ask + last.put_ask)) * first.multiplier
    fees = 4 * fee_per_contract + turnover * fee_per_share
    return HedgeOutcome(option_pnl, stock_cash, fees, option_pnl + stock_cash - fees, turnover)


def event_straddle_edge(entry, *, decision_at, calendar_known_at, event_at,
                        forecast_known_at, forecast_expiry_absolute_move, costs_per_share):
    """ATM short-straddle edge in dollars/share under a caller's expiry-matched forecast.

    The forecast covers all movement through expiry. A positive diagnostic needs
    separate risk admission. The known event must occur before expiry.
    """
    clocks = (decision_at, calendar_known_at, event_at, forecast_known_at)
    if (not isinstance(entry, StraddleMark) or not _valid(entry) or not all(map(_aware, clocks))
            or entry.observed != decision_at
            or not calendar_known_at <= decision_at < event_at < entry.expiry
            or forecast_known_at > decision_at
            or not all(_number(v) and v >= 0 for v in (forecast_expiry_absolute_move, costs_per_share))):
        raise ValueError("invalid event forecast, timestamps or quotes")
    # Require the strike to lie inside the executable stock quote so absolute
    # movement from strike has the same reference as the forecast.
    if not entry.stock_bid <= entry.strike <= entry.stock_ask:
        raise ValueError("forecast requires an at-the-money strike")
    return entry.call_bid + entry.put_bid - forecast_expiry_absolute_move - costs_per_share
