"""Formation-only, same-calendar-month relative return ranks (Heston–Sadka analogue)."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from statistics import fmean
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class MonthlyReturn:
    con_id: int
    benchmark_id: int
    year: int
    month: int
    known_at: datetime
    adjusted_return: float
    benchmark_return: float


def monthly_seasonal_ranks(rows, members, *, benchmark_id, target_year, target_month,
                           as_of, membership_known_at, years=5):
    """Use one full monthly return per name/year. Target is this or the next NY month."""
    if (type(years) is not int or years < 2 or type(target_year) is not int
            or type(target_month) is not int or not 1 <= target_month <= 12
            or type(benchmark_id) is not int or benchmark_id <= 0
            or not all(isinstance(t, datetime) and t.utcoffset() is not None
                       for t in (as_of, membership_known_at)) or membership_known_at > as_of):
        raise ValueError("invalid point-in-time window")
    ny = ZoneInfo("America/New_York")
    local = as_of.astimezone(ny)
    if 12*(target_year-local.year) + target_month-local.month not in (0, 1):
        raise ValueError("target must be current or next month")
    roster = tuple(members)
    if (len(roster) < 2 or any(type(cid) is not int or cid <= 0 for cid in roster)
            or len(set(roster)) != len(roster) or benchmark_id in roster):
        raise ValueError("invalid declared stock universe")
    panel, market = {}, {}
    for row in rows:
        if (not isinstance(row, MonthlyReturn)
                or type(row.con_id) is not int or row.con_id not in roster
                or type(row.benchmark_id) is not int or row.benchmark_id != benchmark_id
                or type(row.year) is not int or not target_year-years <= row.year < target_year
                or type(row.month) is not int or row.month != target_month
                or not isinstance(row.known_at, datetime)
                or row.known_at.utcoffset() is None or row.known_at > as_of
                or not all(type(v) in (float, int) and isfinite(v) and v >= -1
                           for v in (row.adjusted_return, row.benchmark_return))):
            raise ValueError("invalid annual-lag monthly receipt")
        known = row.known_at.astimezone(ny)
        if (known.year, known.month) <= (row.year, row.month):
            raise ValueError("full calendar month had not elapsed at publication")
        key = (row.con_id, row.year)
        if key in panel or market.setdefault(row.year, row.benchmark_return) != row.benchmark_return:
            raise ValueError("duplicate or inconsistent monthly receipt")
        panel[key] = row.adjusted_return-row.benchmark_return
    if len(panel) != len(roster)*years:
        raise ValueError("incomplete cohort or annual lags")
    scores = [(cid, fmean(panel[cid, year] for year in range(target_year-years, target_year)))
              for cid in roster]
    return tuple(sorted(scores, key=lambda item: (-item[1], item[0])))
