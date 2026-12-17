"""A point-in-time prior-loser screen for a January rebound hypothesis."""
from dataclasses import dataclass
from datetime import date, datetime
from math import floor, isfinite
from zoneinfo import ZoneInfo

from .calendar_windows import CalendarRule, CalendarSchedule, calendar_matches


@dataclass(frozen=True)
class YearReturnReceipt:
    con_id: int
    start_close: datetime
    end_close: datetime
    adjusted_start: float
    adjusted_end: float
    known_at: datetime


def _valid_adjusted_price(value):
    try:
        return type(value) in (float, int) and isfinite(value) and value > 0
    except OverflowError:
        return False


def january_prior_losers(session: date, schedule: CalendarSchedule, *, as_of: datetime,
                        universe: frozenset[int], membership_known_at: datetime,
                        receipts, tail_fraction=.2):
    """Select negative-return names in the bottom fraction of the frozen universe.

    Require synchronized adjusted prior-year endpoint closes. Include ties at
    the boundary. An empty set can mean that the date or return filter failed.
    This is a calendar-conditioned return screen, not proof anyone sold for tax.
    """
    if not calendar_matches(CalendarRule("JANUARY_FIRST_FIVE"), session, schedule, as_of=as_of):
        return frozenset()
    if (not isinstance(universe, frozenset) or len(universe) < 2
            or any(type(cid) is not int or cid <= 0 for cid in universe)
            or not isinstance(membership_known_at, datetime) or membership_known_at.utcoffset() is None
            or type(tail_fraction) not in (int,float) or not 0 < tail_fraction <= .5):
        raise ValueError("invalid point-in-time universe or tail fraction")
    rows = tuple(receipts)
    if (len(rows) != len(universe) or not all(isinstance(r, YearReturnReceipt) for r in rows)
            or {r.con_id for r in rows} != universe):
        raise ValueError("every contract must have one return receipt")
    first = rows[0]
    ny = ZoneInfo("America/New_York")
    for row in rows:
        if (type(row.con_id) is not int or any(not isinstance(t,datetime) or t.utcoffset() is None
                    for t in (row.start_close,row.end_close,row.known_at))
                or (row.start_close, row.end_close) != (first.start_close, first.end_close)
                or not membership_known_at <= row.end_close <= row.known_at <= as_of
                or not all(_valid_adjusted_price(value) for value in (row.adjusted_start, row.adjusted_end))):
            raise ValueError("invalid synchronized return receipt")
    dates = [t.astimezone(ny).date() for t in (first.start_close,first.end_close)]
    if not all(d.year == session.year-offset and calendar_matches(
            CalendarRule("YEAR_END"), d, schedule, as_of=as_of) for d,offset in zip(dates,(2,1))):
        raise ValueError("require the last covered session of each preceding year")
    returns = [(r.adjusted_end/r.adjusted_start-1, r.con_id) for r in rows]
    if not all(isfinite(ret) for ret,_ in returns):
        raise ValueError("invalid return")
    boundary = sorted(returns)[max(1,floor(len(rows)*tail_fraction))-1][0]
    return frozenset(cid for ret,cid in returns if ret < 0 and ret <= boundary)
