from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.time_based_seasonality.conditioned_calendar import (
    CalendarSchedule, YearReturnReceipt, january_prior_losers
)

def clock(y,m,d):
    return datetime(y,m,d,21,tzinfo=timezone.utc)
first = date(2025,12,1)
days = [first+timedelta(days=i) for i in range((date(2027,1,31)-first).days+1)]
schedule = CalendarSchedule(clock(2025,11,1),tuple((d,d.weekday()<5 and d!=date(2027,1,1)) for d in days))
start,end,now=clock(2025,12,31),clock(2026,12,31),clock(2027,1,4)
rows = tuple(YearReturnReceipt(i,start,end,100,p,end) for i,p in enumerate([80,80,94,105,135],1))
def screen(**changes):
    args=dict(session=now.date(), schedule=schedule, as_of=now, universe=frozenset(range(1,6)),
              membership_known_at=start,receipts=rows)
    return january_prior_losers(**(args|changes))
def test_loser_ties_and_no_january_indiscriminate_entry():
    assert screen()=={1,2}
    assert screen(receipts=tuple(replace(r,adjusted_end=r.adjusted_end+25) for r in rows))==set()
    assert screen(session=date(2027,1,12),as_of=clock(2027,1,12))==set()
@pytest.mark.parametrize("changes", [dict(receipts=rows[:-1]),dict(membership_known_at=now),
    dict(receipts=(replace(rows[0],known_at=now+timedelta(days=1)),)+rows[1:]),
    dict(receipts=tuple(replace(r,end_close=end-timedelta(days=1)) for r in rows))])
def test_bad_provenance(changes):
    with pytest.raises(ValueError):
        screen(**changes)


@pytest.mark.parametrize("field", ["adjusted_start", "adjusted_end"])
def test_oversized_prices_are_invalid_synchronized_receipts(field):
    assert screen() == {1, 2}
    invalid = replace(rows[0], **{field: 10**400})

    with pytest.raises(ValueError, match="invalid synchronized return receipt"):
        screen(receipts=(invalid, *rows[1:]))
