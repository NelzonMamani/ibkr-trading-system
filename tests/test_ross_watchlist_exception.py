import csv
from datetime import datetime, timezone
import json

import pytest

from src.strategies.ross_momentum.observation_reports import trigger_files
from src.strategies.ross_momentum.observation_selection import select, watchlist_review


def evaluate(price=11, previous=10, shares=1_000_000, rvol=5, news="ISSUER_EVENT",
             volume=1_000_000, **extra):
    at = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
    q = dict(symbol="XYZ", con_id=42, request_id=5, frozen_utc=at.isoformat(),
             rank=1, last=price, **extra)
    e = dict(q, quote_valid=True, review_ready=news == "ISSUER_EVENT", receipt_ids={"daily": 7},
             catalyst={"status": news}, volume_status="TWS_CALIBRATED",
             volume=volume, float_status="CORROBORATED", float_shares=shares,
             rvol_status="VERIFIED", rvol_20d=rvol)
    daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=7, state="COMPLETE",
                 ended_utc=at.isoformat(), items=[dict(date="20261218", ohlc=[previous]*4)])
    return select(q, e, [daily], "20261218", at)


@pytest.mark.parametrize("change,key", [
    (dict(price=10.50), "gain_pct"), (dict(price=10.99), "gain_pct"),
    (dict(price=25), "price"), (dict(shares=50_000_000), "float_shares"),
    (dict(rvol=2), "rvol"), (dict(news="UNKNOWN"), "catalyst")])
def test_exactly_one_exception_for_observation(change, key):
    result = evaluate(**change)
    watch = result["ross_preferences"]["watchlist_review"]
    assert watch["tier"] == "FLEX" and watch["exceptions"] == [key]
    assert result["state"] != "SELECTED" and watch["execution_allowed"] is False


@pytest.mark.parametrize("change", [
    dict(price=25.01), dict(price=.99, previous=.8), dict(shares=50_000_001),
    dict(rvol=1.99), dict(rvol=2, news="UNKNOWN"), dict(shares=50_000_000, price=25),
    dict(news="VETO"), dict(news="UNKNOWN", volume=999999), dict(halted=True),
    dict(broker_error=1), dict(rvol=None), dict(price=10.49), dict(price=10.50, rvol=2)])
def test_exclusions(change):
    assert evaluate(**change)["ross_preferences"]["watchlist_review"]["tier"] == "EXCLUDED"


def test_adverse_evidence_beats_missing_news():
    result = evaluate(news="UNKNOWN")
    assert watchlist_review(result["pillars"], valid=True, rank=1, adverse=True)["tier"] == "EXCLUDED"


def test_watchlist_limit_standard_first_and_no_trade_authority():
    rows = [dict(evaluate(rvol=2 if i <= 2 else 5), symbol=f"T{i}", con_id=i, rank=i,
                 execution_allowed=False, manual_symbol=False, lane="E1_SELECTION",
                 decision_utc="2026-12-21T14:30:00+00:00") for i in range(1, 17)]
    output = trigger_files("\n".join(map(json.dumps, rows + [rows[0]])))
    watch = list(csv.DictReader(output["ross_watchlist_review.csv"].splitlines()))
    assert len(watch) == 15 and watch[0]["symbol"] == "T3" and watch[-1]["symbol"] == "T1"
    assert all(x["execution_allowed"] == "False" for x in watch)


@pytest.mark.parametrize("key", ["float_shares", "gain_pct", "rvol"])
def test_only_explicit_absence_can_use_missing_input_rule(key):
    pillars = evaluate()["pillars"]
    pillars[key].update(value=None, status="UNKNOWN")
    assert watchlist_review(pillars, valid=True, rank=1)["tier"] == "EXCLUDED"
    watch = watchlist_review(pillars, valid=True, rank=1, unavailable=key)
    assert watch["tier"] == "FLEX" and watch["reason"] == "MISSING_INPUT"


def test_ten_percent_gain_remains_standard():
    result = evaluate(price=11, previous=10)
    assert result["ross_preferences"]["watchlist_review"]["tier"] == "STANDARD"
    assert result["state"] == "SELECTED"
