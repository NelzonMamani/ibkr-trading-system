"""Research windows from a supplied consecutive NYSE-session schedule and price observations."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite
from statistics import fmean
from zoneinfo import ZoneInfo


NY = ZoneInfo("America/New_York")
HALF = timedelta(minutes=30)
BRIDGE_METHODS = frozenset({"ORDINARY_OVERNIGHT", "WEEKEND_OVERNIGHT", "HOLIDAY_OVERNIGHT"})
CLOCK_METHODS = BRIDGE_METHODS | frozenset({"OPEN_HALF_HOUR", "MIDDAY_HALF_HOUR", "CLOSE_HALF_HOUR",
                           "SAME_HALF_HOUR", "CLOSE_TO_OPEN", "OPEN_TO_CLOSE", "GAO_FIRST_TO_LAST"})


@dataclass(frozen=True)
class USSession:
    label: date
    open: datetime
    close: datetime
    known_at: datetime


@dataclass(frozen=True)
class MarketClosure:
    label: date
    reason: str  # HOLIDAY or UNSCHEDULED
    known_at: datetime


def _bridge(left, right, closures):
    gap = (right.label - left.label).days
    if not 0 < gap <= 10:
        return None
    weekday_gaps = [left.label + timedelta(days=n) for n in range(1, gap)
                    if (left.label + timedelta(days=n)).weekday() < 5]
    if weekday_gaps:
        if any(day not in closures for day in weekday_gaps):
            return None
        if any(closures[day].reason != "HOLIDAY" or closures[day].known_at > left.close
               for day in weekday_gaps):
            return "UNPLANNED_GAP"
        return "HOLIDAY_OVERNIGHT"
    if gap == 3 and left.label.weekday() == 4 and right.label.weekday() == 0:
        return "WEEKEND_OVERNIGHT"
    return "ORDINARY_OVERNIGHT" if gap == 1 else None


@dataclass(frozen=True)
class ClockPrice:
    con_id: int
    at: datetime
    known_at: datetime
    price: float


@dataclass(frozen=True)
class IntradayWindow:
    kind: str
    con_id: int
    start: datetime
    end: datetime
    forecast_return: float  # historical mean, or first-half-hour predictor for Gao
    samples: int


def _aware(v):
    return isinstance(v, datetime) and v.utcoffset() is not None


def _valid_session(s, as_of):
    return (isinstance(s, USSession) and all(_aware(t) for t in (s.open, s.close, s.known_at))
            and s.known_at <= as_of and s.open < s.close
            and s.open.astimezone(NY).date() == s.label == s.close.astimezone(NY).date()
            and s.open.astimezone(NY).time() == time(9,30)
            and s.close.astimezone(NY).time() in (time(13), time(16))
            and s.label.weekday() < 5)


def _interval(kind, sessions, index, slot):
    s = sessions[index]
    if kind == "CLOSE_TO_OPEN" or kind in BRIDGE_METHODS:
        return (sessions[index-1].close, s.open) if index else None
    if kind == "OPEN_TO_CLOSE":
        return s.open, s.close
    if kind == "OPEN_HALF_HOUR":
        start = s.open
    elif kind == "MIDDAY_HALF_HOUR":
        start = datetime.combine(s.label, time(12), NY)
    elif kind in ("CLOSE_HALF_HOUR", "GAO_FIRST_TO_LAST"):
        start = s.close - HALF
    else:
        start = s.open + slot * HALF
    return (start, start+HALF) if start+HALF <= s.close else None


def clock_setup(kind, con_id, sessions, marks, *, as_of, slot=0, min_samples=3, closures=()):
    """At the scheduled entry clock, form a long candidate from already observed prices.

    Last session is the target. For CLOSE_TO_OPEN the decision is its preceding
    session close. Supplied schedules must cover every exchange session in order.
    Same-slot trailing expectancy is a single-instrument research adaptation.
    """
    if (kind not in CLOCK_METHODS or not _aware(as_of) or type(con_id) is not int or con_id <= 0
            or type(slot) is not int or not 0 <= slot < 13
            or type(min_samples) is not int or min_samples < 2):
        return None
    sessions = tuple(sessions)
    if (not sessions or any(not _valid_session(s, as_of) for s in sessions)
            or any(a.close >= b.open for a,b in zip(sessions, sessions[1:]))):
        return None
    target = _interval(kind, sessions, len(sessions)-1, slot)
    if not target or as_of != target[0]:
        return None
    bridge_kinds = {}
    if kind in BRIDGE_METHODS:
        by_day = {}
        open_days = {s.label for s in sessions}
        for c in closures:
            if (not isinstance(c, MarketClosure) or type(c.label) is not date or c.label in by_day
                    or c.label in open_days or c.reason not in ("HOLIDAY", "UNSCHEDULED")
                    or not _aware(c.known_at) or c.known_at > as_of):
                return None
            by_day[c.label] = c
        bridge_kinds = {i: _bridge(sessions[i-1], sessions[i], by_day) for i in range(1, len(sessions))}
        if None in bridge_kinds.values() or bridge_kinds.get(len(sessions)-1) != kind:
            return None
    prices = {}
    for mark in marks:
        if (not isinstance(mark, ClockPrice)
                or type(mark.con_id) is not int or mark.con_id != con_id
                or not _aware(mark.at) or not _aware(mark.known_at)
                or mark.at > mark.known_at or mark.known_at > as_of
                or type(mark.price) not in (int,float) or not isfinite(mark.price) or mark.price <= 0
                or mark.at in prices):
            return None
        prices[mark.at] = mark.price
    if kind == "GAO_FIRST_TO_LAST":
        if len(sessions) < 2:
            return None
        intervals = [(sessions[-2].close, sessions[-1].open+HALF)]
    else:
        intervals = [_interval(kind, sessions, i, slot) for i in range(len(sessions)-1)
                     if not bridge_kinds or bridge_kinds.get(i) == kind]
        intervals = [interval for interval in intervals if interval is not None]
        if len(intervals) < min_samples:
            return None
    if any(a not in prices or b not in prices or b > as_of for a,b in intervals):
        return None
    predictor = fmean(prices[b]/prices[a]-1 for a,b in intervals)
    if not isfinite(predictor) or predictor <= 0:
        return None
    return IntradayWindow(kind, con_id, *target, predictor, len(intervals))
