"""Monthly sign transition of equity total return in excess of reinvested cash.

Each observation represents a completed civil month and supplies growth factors
(e.g. 1.01 means +1%). Input series must use the same currency.
"""
from dataclasses import dataclass
from datetime import date, datetime
from math import fsum, isfinite, log
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class MonthlyGrossReturn:
    con_id: int
    month: date  # First civil day of the covered month.
    stock_gross: float
    cash_gross: float
    known_at: datetime  # Availability of both finalized observations.
    cash_index: str
    currency: str = "USD"


def _month_index(day):
    return day.year * 12 + day.month - 1


def _positive_finite(value):
    if type(value) not in (int, float) or value <= 0:
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def detect_excess_12m(receipts, *, con_id, as_of):
    """True when the most recently completed 12-month window becomes positive."""
    if (type(con_id) is not int or con_id <= 0 or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or not isinstance(receipts, (list, tuple))):
        return False
    ny = ZoneInfo("America/New_York")
    current = _month_index(as_of.astimezone(ny))
    observations = {}
    indices = set()
    for row in receipts:
        if (not isinstance(row, MonthlyGrossReturn) or not isinstance(row.known_at, datetime)
                or row.known_at.utcoffset() is None):
            return False
        if row.known_at > as_of:
            continue
        if type(row.month) is not date or row.month.day != 1:
            return False
        month = _month_index(row.month)
        if not current - 13 <= month < current:
            continue
        if (type(row.con_id) is not int or row.con_id != con_id or row.currency != "USD"
                or type(row.cash_index) is not str or not row.cash_index.strip()
                or month in observations or _month_index(row.known_at.astimezone(ny)) <= month
                or not (_positive_finite(row.stock_gross) and _positive_finite(row.cash_gross))):
            return False
        indices.add(row.cash_index)
        observations[month] = log(row.stock_gross) - log(row.cash_gross)
    if len(indices) != 1 or len(observations) != 13:
        return False
    ordered = [observations[month] for month in range(current - 13, current)]
    return fsum(ordered[:-1]) <= 0 < fsum(ordered[1:])
