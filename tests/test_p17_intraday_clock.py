from datetime import date, datetime, time, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.time_based_seasonality.intraday_clock import (
    ClockPrice, HALF, NY, USSession, clock_setup,
)


def session(day, early=False):
    return USSession(day, datetime.combine(day, time(9,30), NY),
                     datetime.combine(day, time(13 if early else 16), NY),
                     datetime(2026,1,1,tzinfo=timezone.utc))


days = [session(date(2026,10,29)), session(date(2026,10,30)), session(date(2026,11,2)),
        session(date(2026,11,3)), session(date(2026,11,4))]
def marks(prices):
    return tuple(ClockPrice(44, t, t, value) for t,value in prices.items())


@pytest.mark.parametrize("kind,offset", [("OPEN_HALF_HOUR",0),("MIDDAY_HALF_HOUR",5),
                                        ("CLOSE_HALF_HOUR",12),("SAME_HALF_HOUR",3)])
def test_positive_history_only_at_right_clock(kind,offset):
    starts = [s.open+offset*HALF for s in days]
    prices = {t: 100 for t in starts[:-1]} | {t+HALF:101 for t in starts[:-1]}
    sig = clock_setup(kind,44,days,marks(prices),as_of=starts[-1],slot=offset)
    assert sig.samples == 4 and sig.forecast_return == pytest.approx(.01)
    assert starts[0].astimezone(timezone.utc).hour + 1 == starts[-1].astimezone(timezone.utc).hour
    assert clock_setup(kind,44,days,marks(prices),as_of=starts[-1]-HALF,slot=offset) is None


def test_overnight_uses_next_exchange_open_and_daytime_is_distinct():
    prices = {s.open:105+i for i,s in enumerate(days[:-1])} | {s.close:100+i for i,s in enumerate(days[:-1])}
    overnight = clock_setup("CLOSE_TO_OPEN",44,days,marks(prices),as_of=days[-2].close)
    assert overnight.end == days[-1].open
    assert clock_setup("OPEN_TO_CLOSE",44,days,marks(prices),as_of=days[-1].open) is None


def test_early_close_gao_uses_previous_close_not_open_gap_and_refuses_future():
    ss = [session(date(2026,11,25)), session(date(2026,11,27),True)]
    start = ss[-1].close-HALF
    obs = marks({ss[0].close:100,ss[1].open:110,ss[1].open+HALF:105})
    out = clock_setup("GAO_FIRST_TO_LAST",44,ss,obs,as_of=start)
    assert out.start.hour == 12 and out.end.hour == 13 and out.forecast_return == pytest.approx(.05)
    assert clock_setup("GAO_FIRST_TO_LAST",44,ss,obs+(replace(obs[1],at=start,known_at=start+HALF),),as_of=start) is None
    assert clock_setup("GAO_FIRST_TO_LAST",44,ss,obs[:-1]+(replace(obs[-1],con_id=43),),as_of=start) is None
    assert clock_setup("SAME_HALF_HOUR",44,ss,obs,as_of=start,slot=12) is None


def test_weekend_history_conditions_on_ordinary_weekends_and_crosses_dst():
    from datetime import timedelta
    # Cover all weekdays in this period, including the US DST change on Nov 1.
    first, last = date(2026,10,12), date(2026,11,2)
    dates = [first+timedelta(days=n) for n in range((last-first).days+1)]
    ss = [session(d) for d in dates if d.weekday()<5]
    prices = {}
    for a,b in zip(ss[:-2],ss[1:-1]):
        if a.label.weekday() == 4:
            prices.update({a.close:100,b.open:101})
    args = dict(as_of=ss[-2].close,min_samples=2)
    out = clock_setup("WEEKEND_OVERNIGHT",44,ss,marks(prices),**args)
    assert out.samples == 2 and out.start.utcoffset() != out.end.utcoffset()
    assert clock_setup("ORDINARY_OVERNIGHT",44,ss,marks(prices),**args) is None


def test_holiday_holding_requires_causal_closure_receipts_and_declines_unscheduled_gap():
    from src.strategies.time_based_seasonality.intraday_clock import MarketClosure
    # Synthetic calendar with three declared weekday holidays.
    first = date(2026,11,2)
    closed = {date(2026,11,d) for d in (4,11,18)}
    dates = [first+timedelta(days=n) for n in range(18)]
    ss = [session(d) for d in dates if d.weekday()<5 and d not in closed]
    receipts = [MarketClosure(d,"HOLIDAY",ss[0].known_at) for d in sorted(closed)]
    prices = {}
    for a,b in zip(ss[:-2],ss[1:-1]):
        if (b.label-a.label).days == 2:
            prices.update({a.close:100,b.open:101})
    args = dict(as_of=ss[-2].close,min_samples=2)
    good = clock_setup("HOLIDAY_OVERNIGHT",44,ss,marks(prices),closures=receipts,**args)
    assert good.samples == 2 and good.end == ss[-1].open
    for bad in [receipts[:-1], receipts[:-1]+[replace(receipts[-1],reason="UNSCHEDULED")],
                receipts[:-1]+[replace(receipts[-1],known_at=ss[-1].open)]]:
        assert clock_setup("HOLIDAY_OVERNIGHT",44,ss,marks(prices),closures=bad,**args) is None


@pytest.mark.parametrize(
    ("contract_id", "alias"),
    [(44, 44.0), (1, True)],
)
def test_open_half_hour_requires_integer_price_mark_contract(contract_id, alias):
    starts = [s.open for s in days]
    prices = {t: 100 for t in starts[:-1]} | {t + HALF: 101 for t in starts[:-1]}
    valid = tuple(replace(mark, con_id=contract_id) for mark in marks(prices))
    args = ("OPEN_HALF_HOUR", contract_id, days)

    result = clock_setup(*args, valid, as_of=starts[-1])
    assert result.samples == 4
    assert result.forecast_return == pytest.approx(.01)
    foreign = (replace(valid[0], con_id=contract_id + 1), *valid[1:])
    assert clock_setup(*args, foreign, as_of=starts[-1]) is None
    malformed = (replace(valid[0], con_id=alias), *valid[1:])
    assert clock_setup(*args, malformed, as_of=starts[-1]) is None
