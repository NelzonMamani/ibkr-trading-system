"""Synthetic full-date rows only. Never invoke the live regime adapter."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

import pytest

from src.strategies.mean_reversion.regime_permissions import (
    ScheduledWindow, measure_synthetic_schedule,
)
from src.strategies.mean_reversion.mean_reversion_strategy_policy import (
    MarketRegimeFacts, MeanReversionPolicyConfig, MeanReversionStrategyPolicy, ScannerFacts,
)

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 14, 50, tzinfo=timezone.utc)
FED = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS = "https://www.bls.gov/schedule/"
BEA = "https://www.bea.gov/news/schedule"
CLASSES = {FED: ["FED_FOMC_RATE_STATEMENT", "FED_FOMC_CHAIR_PRESS_CONFERENCE"],
           BLS: ["BLS_EMPLOYMENT_SITUATION", "BLS_CONSUMER_PRICE_INDEX"],
           BEA: ["BEA_GDP_ADVANCE", "BEA_GDP_SECOND", "BEA_GDP_THIRD",
                 "BEA_PERSONAL_INCOME_AND_OUTLAYS"]}


def tape():
    return dict(schema="P03_SYNTHETIC_SCHEDULE_V1", date="2026-12-14",
                publishers={url: dict(verified=NOW.isoformat(),
                    valid_through=(NOW+timedelta(minutes=15)).isoformat(),
                    classes={name: [] for name in names}) for url, names in CLASSES.items()})


def insert(sample, url, name, instant):
    event = dict(id=name, utc=instant.isoformat(), zone=NY.key,
                 local=instant.astimezone(NY).replace(tzinfo=None).isoformat())
    sample["publishers"][url]["classes"][name].append(event)
    return event


def measure(sample, at=NOW):
    raw = json.dumps(sample).encode()
    return measure_synthetic_schedule(raw, expected_sha256=sha256(raw).hexdigest(), assessed_at=at)


@pytest.mark.parametrize("url,name", [(url, name) for url, names in CLASSES.items() for name in names])
def test_closed_windows_and_explicit_empty_class(url, name):
    sample = tape()
    assert measure(sample) == (ScheduledWindow.OUTSIDE, ())
    before, after = (30, 90) if url == FED else (15, 30)
    for offset, direction in ((before, 1), (-after, -1)):
        start = NOW + timedelta(minutes=offset)
        event = insert(sample, url, name, start)
        assert measure(sample) == (ScheduledWindow.INSIDE, (name,))
        sample["publishers"][url]["classes"][name].remove(event)
        insert(sample, url, name, start+timedelta(microseconds=direction))
        assert measure(sample) == (ScheduledWindow.OUTSIDE, ())
        sample["publishers"][url]["classes"][name].clear()
    del sample["publishers"][url]["classes"][name]
    assert measure(sample) == (ScheduledWindow.UNKNOWN, ())


def test_overlaps_and_revision_conflicts():
    sample = tape()
    insert(sample, FED, CLASSES[FED][0], NOW)
    other = insert(sample, BLS, CLASSES[BLS][1], NOW)
    assert measure(sample) == (ScheduledWindow.INSIDE, (CLASSES[FED][0], CLASSES[BLS][1]))
    other["id"] = CLASSES[FED][0]
    assert measure(sample) == (ScheduledWindow.UNKNOWN, ())


@pytest.mark.parametrize("change", [{"local": "2026-12-14"}, {"zone": "UTC"},
                                    {"utc": "2026-12-14T14:51:00Z"}, {"utc": "2026-12-14T14:50:00"}])
def test_invalid_clocks_never_become_clear(change):
    sample = tape()
    insert(sample, FED, CLASSES[FED][0], NOW).update(change)
    assert measure(sample) == (ScheduledWindow.UNKNOWN, ())


def test_freshness_and_pinned_bytes():
    sample = tape()
    assert measure(sample, NOW-timedelta(microseconds=1))[0] == ScheduledWindow.UNKNOWN
    assert measure(sample, NOW+timedelta(minutes=15))[0] == ScheduledWindow.UNKNOWN
    assert measure(sample, NOW+timedelta(minutes=15, microseconds=-1))[0] == ScheduledWindow.OUTSIDE
    raw = json.dumps(sample).encode()
    assert measure_synthetic_schedule(raw+b" ", expected_sha256=sha256(raw).hexdigest(),
                                      assessed_at=NOW)[0] == ScheduledWindow.UNKNOWN
    sample["publishers"][BLS]["valid_through"] = (NOW+timedelta(minutes=16)).isoformat()
    assert measure(sample)[0] == ScheduledWindow.UNKNOWN


@pytest.mark.parametrize("status,reason", [
    ("clear", None), ("event", "MACRO_EVENT_WINDOW_VETO"), ("missing", "MACRO_EVENT_STATE_UNKNOWN")])
def test_synthetic_policy_signal_requires_independent_event_evidence(status, reason):
    sample = tape()
    if status == "event":
        insert(sample, BEA, CLASSES[BEA][0], NOW)
    if status == "missing":
        del sample["publishers"][BEA]
    window, _ = measure(sample)
    event = {ScheduledWindow.INSIDE: True, ScheduledWindow.OUTSIDE: False}.get(window)
    regime = MarketRegimeFacts(spy_trending_up=False, spy_trending_down=False,
        qqq_trending_up=False, qqq_trending_down=False, major_macro_event_window=event)
    facts = ScannerFacts(symbol="SYN", last=90., bid=89.99, ask=90.01, spread=.02,
        vwap=100., ema9=100., ema20=100., atr=5., is_rth=True, minutes_since_open=20,
        quote_time_valid=True, data_quality_ok=True, has_fresh_news=False, halt_flag=False,
        volume_deceleration_flag=True, rejection_wick_down_flag=True)
    decision = MeanReversionStrategyPolicy(MeanReversionPolicyConfig()).evaluate_symbol(facts, regime)
    if reason:
        assert decision.reason == reason and decision.intent is None
    else:
        assert decision.allowed and decision.setup == "VWAP_EXTENSION_SNAPBACK"
        assert decision.intent.stop_price < decision.intent.entry_price < decision.intent.target_price


@pytest.mark.parametrize("at,local", [
    (datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc), "2026-11-01T01:30:00"),
    (datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc), "2026-11-01T01:30:00"),
    (datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc), "2026-03-08T02:30:00"),
])
def test_unresolved_wall_clock_never_clears_a_full_date(at, local):
    sample = tape()
    # Assessment later that morning still requires the whole day's declarations.
    assessed = at.replace(hour=14)
    sample["date"] = assessed.date().isoformat()
    for source in sample["publishers"].values():
        source.update(verified=assessed.isoformat(), valid_through=(assessed+timedelta(minutes=10)).isoformat())
    assert measure(sample, assessed)[0] == ScheduledWindow.OUTSIDE
    insert(sample, BLS, CLASSES[BLS][1], at)["local"] = local
    assert measure(sample, assessed)[0] == ScheduledWindow.UNKNOWN
