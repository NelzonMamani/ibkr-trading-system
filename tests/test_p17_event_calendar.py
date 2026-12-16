from datetime import datetime, timedelta
from dataclasses import replace
import pytest
from src.strategies.time_based_seasonality.event_calendar import (
    NY, MarketSession, ScheduledEvent, event_windows,
)

def t(day, hour=0):
    return datetime(2026, 11, day, hour, tzinfo=NY)

known = t(1)
cal = tuple(MarketSession(t(d).date(), known, None if d in (26,28,29) else t(d,9).replace(minute=30),
                          None if d in (26,28,29) else t(d,13 if d == 27 else 16)) for d in range(24,31))

def event(kind, at):
    return ScheduledEvent("e",kind,known,at,"fixture-exchange")

def at(e, clock, **kwargs):
    return [w.variant for w in event_windows(e,cal,as_of=clock,**kwargs)]

def test_holiday_and_early_close():
    e = event("EXCHANGE_HOLIDAY", t(26))
    assert at([e], t(25,15)) == ["PRE_HOLIDAY"]
    assert at([e], t(27,12)) == ["POST_HOLIDAY"]
    assert at([e], t(27,13)) == []
    assert at([e], t(30,11)) == []

def test_known_event_window_excludes_release_and_cancellations():
    e = event("FOMC_ANNOUNCEMENT", t(25,14))
    assert at([e], t(24,13)) == []
    assert at([e], t(24,14)) == ["PRE_FOMC_24H"]
    assert at([e], t(25,14)) == []
    cancel = replace(e, known_at=t(25,10), cancelled=True)
    assert at([e,cancel], t(24,15)) == ["PRE_FOMC_24H"]
    assert at([e,cancel], t(25,11)) == []

@pytest.mark.parametrize("kind", ["MONTHLY_EXPIRY","QUARTERLY_EXPIRY"])
def test_expiry_only_on_supplied_session(kind):
    e=event(kind,t(27,13))
    assert at([e],t(27,11)) == [kind+"_SESSION"]
    assert at([e],t(25,11)) == []

def test_index_rebalance_exact_constituent_and_effective_close():
    e=replace(event("INDEX_REBALANCE",t(27,13)),affected_ids=frozenset({17}))
    assert at([e], t(27,12).replace(minute=30),con_id=17) == ["INDEX_REBALANCE_CLOSE"]
    assert at([e], t(27,12),con_id=17) == []
    assert at([e], t(27,12).replace(minute=59),con_id=18) == []

def test_incomplete_or_conflicting_input():
    with pytest.raises(ValueError):
        event_windows([],cal[:2]+cal[3:],as_of=t(27,12))
    e=event("FOMC_ANNOUNCEMENT",t(25,14))
    with pytest.raises(ValueError):
        at([e,replace(e,cancelled=True)],t(25,12))


def test_earnings_preannouncement_is_instrument_specific_and_ends_before_release():
    release = t(25, 16)
    e = replace(event("ISSUER_EARNINGS",release), affected_ids=frozenset({17}))
    assert at([e], t(25,12),con_id=17) == ["PRE_EARNINGS_24H"]
    assert at([e], t(25,12),con_id=18) == []
    assert at([replace(e, affected_ids=frozenset())], t(25,12),con_id=17) == []


@pytest.mark.parametrize("kind,label",[("CPI_RELEASE","CPI"),("PAYROLL_RELEASE","PAYROLL")])
def test_pre_market_releases_have_no_same_day_rth_pre_window(kind,label):
    from src.strategies.time_based_seasonality.event_calendar import Publication
    e = event(kind, t(25,8).replace(minute=30))
    actual = Publication("e", e.effective_at, e.effective_at, "official")
    assert at([e], t(24,13)) == [f"PRE_{label}_24H"]
    assert at([e], t(25,8)) == []
    clock = t(25,9).replace(minute=30)
    assert at([e], clock) == []
    assert at([e], clock,releases=[actual]) == [f"POST_{label}_RTH_OPEN"]
    assert at([e], t(25,10),releases=[actual]) == []
    assert at([e], clock,releases=[replace(actual,known_at=t(25,10))]) == []


def test_early_actual_publication_ends_scheduled_pre_window():
    from src.strategies.time_based_seasonality.event_calendar import Publication
    e = event("CPI_RELEASE",t(25,14))
    actual = Publication("e",t(25,12),t(25,12),"official")
    assert at([e], t(25,12),releases=[actual]) == ["POST_CPI_RTH_OPEN"]


@pytest.mark.parametrize(
    ("kind", "effective_at", "decision_at"),
    [("ISSUER_EARNINGS", t(25, 16), t(25, 12)),
     ("INDEX_REBALANCE", t(27, 13), t(27, 12).replace(minute=45))],
)
@pytest.mark.parametrize(
    ("member_id", "decision_id", "reason"),
    [(True, 1, "invalid event contract scope"),
     (17.0, 17, "invalid event contract scope"),
     (17, 17.0, "invalid decision contract ID"),
     (1, True, "invalid decision contract ID")],
)
def test_scoped_windows_require_integer_contracts(
    kind, effective_at, decision_at, member_id, decision_id, reason,
):
    receipt = replace(event(kind, effective_at), affected_ids=frozenset({member_id}))
    with pytest.raises(ValueError, match=reason):
        at([receipt], decision_at, con_id=decision_id)


def test_visible_malformed_constituent_cannot_hide_behind_equal_revision():
    receipt = replace(event("ISSUER_EARNINGS", t(25, 16)), affected_ids=frozenset({17}))
    malformed = replace(receipt, affected_ids=frozenset({17.0}))
    decision = t(25, 12)
    with pytest.raises(ValueError, match="invalid event contract scope"):
        at([malformed, receipt], decision, con_id=17)
    future = replace(malformed, known_at=t(25, 13))
    assert at([receipt, future], decision, con_id=17) == ["PRE_EARNINGS_24H"]
    assert at([receipt], decision) == []
