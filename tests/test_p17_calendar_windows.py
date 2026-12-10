from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.time_based_seasonality.calendar_windows import CalendarRule, CalendarSchedule, calendar_matches

T = datetime(2026, 11, 1, tzinfo=timezone.utc)
first = date(2026, 12, 1)
days = tuple(first + timedelta(days=i) for i in range(62))
closed = {date(2026,12,25), date(2027,1,1), date(2027,1,18)}
schedule = CalendarSchedule(T, tuple((d, d.weekday()<5 and d not in closed) for d in days))


def matches(name, ymd, value=0):
    return calendar_matches(CalendarRule(name, value), date.fromisoformat(ymd), schedule, as_of=T)


@pytest.mark.parametrize("name,yes,no", [
    ("TURN_OF_MONTH","2027-01-06","2027-01-07"),
    ("SANTA_LAST5_FIRST2","2026-12-24","2026-12-23"),
    ("SANTA_LAST5_FIRST2","2027-01-05","2027-01-06"),
    ("QUARTER_START","2027-01-04","2027-01-01"),
    ("QUARTER_END","2026-12-31","2026-12-30"),
    ("YEAR_END","2026-12-31","2027-01-04"),
    ("YEAR_START","2027-01-04","2027-01-05"),
    ("FIRST_SESSION_OF_MONTH","2026-12-01","2026-12-02"),
    ("LAST_SESSION_OF_MONTH","2026-12-31","2026-12-30"),
    ("JANUARY","2027-01-14","2026-12-02"),
    ("JANUARY_FIRST_FIVE","2027-01-08","2027-01-11"),
    ("HALLOWEEN_NOV_APR","2026-12-24","2026-12-25")])
def test_windows(name,yes,no):
    assert matches(name,yes)
    assert not matches(name,no)


def test_parameterized_rules():
    assert matches("WEEKDAY","2027-01-04",0)
    assert matches("MONTH_OF_YEAR","2027-01-04",1)
    assert matches("TRADING_DAY_OF_MONTH","2026-12-30",-2)
    assert matches("TRADING_DAY_OF_MONTH","2027-01-05",2)
    assert not matches("SUMMER_MAY_OCT","2026-12-02")


@pytest.mark.parametrize("broken", [replace(schedule, days=schedule.days[1:]),
    replace(schedule, days=schedule.days[:10]+schedule.days[11:]),
    replace(schedule, known_at=T+timedelta(days=1)), replace(schedule, exchange="XLON")])
def test_incomplete_or_unavailable_receipt(broken):
    with pytest.raises(ValueError):
        calendar_matches(CalendarRule("TURN_OF_MONTH"),date(2026,12,30),broken,as_of=T)


def test_half_month_definitions_on_open_and_closed_dates():
    from datetime import date, datetime, timedelta, timezone
    from src.strategies.time_based_seasonality.calendar_windows import CalendarRule, CalendarSchedule, calendar_matches
    cutoff = datetime(2026, 12, 1, tzinfo=timezone.utc)
    first = date(2026, 12, 15)
    second = first + timedelta(days=1)
    closed = second + timedelta(days=1)
    schedule = CalendarSchedule(cutoff, ((first, True), (second, True), (closed, False)))
    for day, expected in ((first, (True, False)), (second, (False, True)), (closed, (False, False))):
        assert tuple(calendar_matches(CalendarRule(rule), day, schedule, as_of=cutoff)
                     for rule in ("FIRST_HALF_MONTH", "SECOND_HALF_MONTH")) == expected
