"""Calendar helpers matching MDC, used only for offline measurement."""
# Read-only sampling hours for the US stock universe, America/New_York.
# https://www.nyse.com/trade/hours-calendars reviewed 2026-12-20 for 2026-28.
# Later years are rule-based projections. Unscheduled exchange changes are unknown.
from datetime import date, datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo
from functools import lru_cache


def _v5_good_friday(y):
    # Gregorian Easter computus, two calendar days earlier.
    a, b, c = y % 19, y // 100, y % 100
    d, e = divmod(b, 4)
    f = (b+8)//25
    g = (b-f+1)//3
    h = (19*a+b-d-g+15)%30
    i, k = divmod(c, 4)
    n = (32+2*e+2*i-h-k)%7
    m = (a+11*h+22*n)//451
    month, offset = divmod(h+n-7*m+114, 31)
    return date(y, month, offset+1) - timedelta(days=2)


@lru_cache(maxsize=32)
def _v5_calendar(y):
    def observed(month, day):
        actual = date(y, month, day)
        # A Saturday New Year's Day does not close the prior trading year.
        shift = 1 if actual.weekday()==6 else -1 if actual.weekday()==5 and month!=1 else 0
        return actual + timedelta(days=shift)

    def nth(month, weekday, index):
        first = date(y, month, 1)
        return first + timedelta(days=(weekday-first.weekday())%7 + 7*(index-1))

    may31 = date(y, 5, 31)
    thanksgiving = nth(11, 3, 4)
    closed = {observed(1, 1), nth(1, 0, 3), nth(2, 0, 3), _v5_good_friday(y),
              may31 - timedelta(days=may31.weekday()), observed(7, 4),
              nth(9, 0, 1), thanksgiving, observed(12, 25)}
    if y >= 2022:
        closed.add(observed(6, 19))
    if y == 2025:
        closed.add(date(2025, 1, 9))
    early = {date(y, 7, 3), thanksgiving+timedelta(days=1), date(y, 12, 24)}
    return frozenset(closed), frozenset(early-closed)


def session(day):
    """Return UTC premarket start, core close and late-session end for a New York date."""
    closed, early = _v5_calendar(day.year)
    if day.weekday() >= 5 or day in closed:
        return None
    ny = ZoneInfo("America/New_York")
    hours = (4, 13, 17) if day in early else (4, 16, 20)
    return tuple(datetime.combine(day, dt_time(hour), ny).astimezone(timezone.utc) for hour in hours)


def prior_sessions(day):
    dates=[]
    while len(dates)<20:
        day-=timedelta(days=1)
        key=day.strftime('%Y%m%d')
        if session(day): dates.append(key)
    return dates
