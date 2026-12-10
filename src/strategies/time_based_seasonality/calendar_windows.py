"""Calendar membership for predeclared US-equity seasonal hypotheses.

A day is a trading session only when the supplied exchange schedule says it is.
Missing evidence raises ValueError; False means a covered day outside the rule.
A matching day identifies the session carrying exposure, without prescribing a
fill price or implying positive expected returns.
"""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(frozen=True)
class CalendarRule:
    name: str
    value: int = 0


@dataclass(frozen=True)
class CalendarSchedule:
    known_at: datetime
    days: tuple[tuple[date, bool], ...]
    exchange: str = "XNYS"


CALENDAR_METHODS = frozenset({
    "WEEKDAY", "MONTH_OF_YEAR", "TRADING_DAY_OF_MONTH", "TURN_OF_MONTH",
    "FIRST_SESSION_OF_MONTH", "LAST_SESSION_OF_MONTH", "QUARTER_END",
    "QUARTER_START", "YEAR_END", "YEAR_START", "JANUARY", "JANUARY_FIRST_FIVE",
    "HALLOWEEN_NOV_APR", "SUMMER_MAY_OCT", "SANTA_LAST5_FIRST2",
    "FIRST_HALF_MONTH", "SECOND_HALF_MONTH",
})


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def calendar_matches(rule, session, schedule, *, as_of):
    """WEEKDAY uses Mon=0; trading day counts from 1 or from -1 at month end."""
    if (not isinstance(rule, CalendarRule) or rule.name not in CALENDAR_METHODS
            or type(rule.value) is not int or type(session) is not date
            or not isinstance(schedule, CalendarSchedule) or schedule.exchange not in {"XNYS", "XNAS", "XASE"}
            or not _aware(as_of) or not _aware(schedule.known_at) or schedule.known_at > as_of):
        raise ValueError("invalid or unavailable calendar rule/schedule")
    if rule.name == "WEEKDAY":
        allowed = range(5)
    elif rule.name == "MONTH_OF_YEAR":
        allowed = range(1, 13)
    elif rule.name == "TRADING_DAY_OF_MONTH":
        allowed = set(range(-23, 24)) - {0}
    else:
        allowed = (0,)
    if rule.value not in allowed:
        raise ValueError("invalid seasonal rule parameter")
    trading = {}
    previous = None
    for day, is_open in schedule.days:
        if (type(day) is not date or type(is_open) is not bool
                or previous is not None and day != previous + timedelta(days=1)):
            raise ValueError("noncontiguous exchange calendar")
        trading[day] = is_open
        previous = day
    if session not in trading:
        raise ValueError("session outside covered schedule")
    if not trading[session]:
        return False
    month = session.month
    if rule.name == "WEEKDAY":
        return session.weekday() == rule.value
    if rule.name == "MONTH_OF_YEAR":
        return month == rule.value
    if rule.name in ("FIRST_HALF_MONTH", "SECOND_HALF_MONTH"):
        # Civil half-month adaptation; individual sessions still require exchange coverage.
        return (session.day <= 15) == (rule.name == "FIRST_HALF_MONTH")
    if rule.name == "JANUARY":
        return month == 1
    if rule.name in ("HALLOWEEN_NOV_APR", "SUMMER_MAY_OCT"):
        return (5 <= month <= 10) == (rule.name == "SUMMER_MAY_OCT")
    first = session.replace(day=1)
    last = session.replace(day=monthrange(session.year, month)[1])
    if first not in trading or last not in trading:
        raise ValueError("ordinal needs a completely covered exchange month")
    sessions = [d for d, opened in trading.items() if first <= d <= last and opened]
    index = sessions.index(session)
    start, end = index+1, index-len(sessions)
    if rule.name == "TRADING_DAY_OF_MONTH":
        return rule.value in (start, end)
    if rule.name == "TURN_OF_MONTH":
        return end == -1 or start <= 3
    if rule.name == "FIRST_SESSION_OF_MONTH":
        return start == 1
    if rule.name == "LAST_SESSION_OF_MONTH":
        return end == -1
    if rule.name == "QUARTER_END":
        return month in (3, 6, 9, 12) and end == -1
    if rule.name == "QUARTER_START":
        return month in (1, 4, 7, 10) and start == 1
    if rule.name == "YEAR_END":
        return month == 12 and end == -1
    if rule.name == "YEAR_START":
        return month == 1 and start == 1
    if rule.name == "JANUARY_FIRST_FIVE":
        return month == 1 and start <= 5
    return (month == 12 and end >= -5) or (month == 1 and start <= 2)
