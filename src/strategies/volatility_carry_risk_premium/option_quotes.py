"""Contract-bound observations for offline US equity-option structure measurements."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Sequence
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class OptionQuote:
    symbol: str
    expiry: date
    right: str
    strike: float
    bid: float
    ask: float
    observed_at: datetime
    multiplier: int = 100
    contract_id: int = 0


def finite_number(value: object) -> bool:
    return type(value) in (float, int) and isfinite(value)


def validate_option_quotes(legs: Sequence[OptionQuote], *, symbol: str, as_of: datetime) -> bool:
    """Require one unexpired standard series, fresh executable sides and unique legs.

    This end-date model excludes expiry-day analysis because an expiry date
    alone cannot distinguish the last trading time or settlement convention.
    """
    if (not isinstance(legs, (list, tuple)) or not legs or not isinstance(symbol, str)
            or not symbol.strip() or not isinstance(as_of, datetime) or as_of.utcoffset() is None):
        return False
    trade_date = as_of.astimezone(ZoneInfo("America/New_York")).date()
    ids = set()
    series = set()
    for leg in legs:
        if (not isinstance(leg, OptionQuote) or leg.symbol != symbol or leg.right not in ("P", "C")
                or type(leg.expiry) is not date or leg.expiry <= trade_date or leg.expiry != legs[0].expiry
                or type(leg.multiplier) is not int or leg.multiplier != 100
                or type(leg.contract_id) is not int or leg.contract_id <= 0 or leg.contract_id in ids
                or not isinstance(leg.observed_at, datetime) or leg.observed_at.utcoffset() is None
                or not timedelta(0) <= as_of - leg.observed_at <= timedelta(seconds=5)
                or not all(finite_number(value) for value in (leg.bid, leg.ask, leg.strike))
                or not 0 < leg.bid <= leg.ask or leg.strike <= 0 or (leg.right, leg.strike) in series):
            return False
        ids.add(leg.contract_id)
        series.add((leg.right, leg.strike))
    return True
