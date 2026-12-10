from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.time_based_seasonality.edge import (
    ReturnWindow, MatchedOccurrence, SeasonalStudy, qualify_edge,
)


def date(year):
    return datetime(year, 1, 2, 15, tzinfo=timezone.utc)


def occurrence(year):
    start = date(year)
    d = timedelta(hours=5)
    event = ReturnWindow(start, start+d, 100, 103, start+d)
    start += timedelta(days=4)
    return MatchedOccurrence(event, ReturnWindow(start, start+d, 100, 101, start+d))


def study():
    return SeasonalStudy(41, "MONTH_END", date(2014), date(2015),
                         tuple(occurrence(y) for y in range(2009, 2014)),
                         tuple(occurrence(y) for y in range(2015, 2021)), 1, 10.)


def assess(row):
    return qualify_edge(row, as_of=date(2022), con_id=41, variant="MONTH_END")


def test_walk_forward_year_level_signs_and_search_penalty():
    row = study()
    verdict = assess(row)
    assert verdict.qualified and verdict.adjusted_p == 1/64
    assert verdict.holdout_mean_net == pytest.approx(.029)
    assert not assess(replace(row, tested_variants=4)).qualified


def test_training_does_not_rescue_failed_control_comparison_or_costs():
    row = study()
    holds = tuple(replace(p, control=replace(p.control, exit=104)) for p in row.holdout)
    assert not assess(replace(row, holdout=holds)).qualified
    assert not assess(replace(row, round_trip_cost_bps=400)).qualified


def test_repeated_occurrence_and_too_few_years_fail():
    row = study()
    assert assess(replace(row, holdout=row.holdout + row.holdout)).reason == "OVERLAPPING_WINDOWS"
    assert assess(replace(row, holdout=row.holdout[1:])).reason == "INSUFFICIENT_DISTINCT_YEARS"


def test_reject_future_data_and_after_the_fact_registration():
    row = study()
    first = row.training[0]
    leaked = replace(first, event=replace(first.event, known_at=date(2020)))
    assert not assess(replace(row, training=(leaked,) + row.training[1:])).qualified
    assert not assess(replace(row, registered_at=date(2020))).qualified


def test_mismatched_horizon_and_instrument_fail():
    row = study()
    p = row.holdout[-1]
    d = timedelta(minutes=1)
    wrong = replace(p, control=replace(p.control, end=p.control.end+d, known_at=p.control.known_at+d))
    assert assess(replace(row, holdout=row.holdout[:-1]+(wrong,))).reason == "UNMATCHED_DURATION"
    assert not assess(replace(row, con_id=7)).qualified


def test_horizon_cannot_borrow_overnight_or_different_intraday_evidence():
    from src.strategies.time_based_seasonality.edge import match_trade_window
    row = study()
    win = row.holdout[0].event
    assert match_trade_window(row, start=win.start, end=win.end)
    assert not match_trade_window(row, start=win.start, end=win.end+timedelta(days=1))
    assert not match_trade_window(row, start=win.start+timedelta(minutes=30),
                                  end=win.end+timedelta(minutes=30))


def test_calendar_event_and_control_must_have_actual_matching_dates():
    from types import SimpleNamespace
    from src.strategies.time_based_seasonality.edge import match_trade_window
    row = study()
    win = row.holdout[0].event
    assert not match_trade_window(row, start=win.start, end=win.end,
                                  calendar_rule=SimpleNamespace(name="WEEKDAY", value=0))
    assert not match_trade_window(row, start=win.start, end=win.end,
                                  calendar_rule=SimpleNamespace(name="JANUARY", value=0))
    def month_control(pair):
        c = pair.control
        return replace(pair, control=replace(c, start=c.start+timedelta(days=31),
            end=c.end+timedelta(days=31), known_at=c.known_at+timedelta(days=31)))
    row = replace(row, training=tuple(map(month_control,row.training)),
                  holdout=tuple(map(month_control,row.holdout)))
    assert match_trade_window(row, start=win.start, end=win.end,
                              calendar_rule=SimpleNamespace(name="JANUARY", value=0))


@pytest.mark.parametrize("name,event_day,control_day", [
    ("FIRST_HALF_MONTH", 15, 16),
    ("SECOND_HALF_MONTH", 16, 15),
])
def test_half_month_dates_and_controls(name, event_day, control_day):
    from types import SimpleNamespace
    from src.strategies.time_based_seasonality.edge import match_trade_window

    def window(day):
        # 01:00 UTC on the next civil date is still the specified NY date.
        start = datetime(2012, 1, day + 1, 1, tzinfo=timezone.utc)
        end = start + timedelta(minutes=30)
        return ReturnWindow(start, end, 100, 103, end)

    event = window(event_day)
    control = window(control_day)
    pair = MatchedOccurrence(event, control)
    row = replace(study(), training=(pair,), holdout=(pair,))
    args = dict(start=event.start, end=event.end, calendar_rule=SimpleNamespace(name=name))
    assert match_trade_window(row, **args)
    assert not match_trade_window(replace(row, training=(replace(pair, event=control),)), **args)
    assert not match_trade_window(replace(row, holdout=(replace(pair, control=event),)), **args)
