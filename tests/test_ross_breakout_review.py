from datetime import datetime, timedelta, timezone
from decimal import Decimal
from tools.ross.trigger_diagnostics import breakout_review

T = datetime(2026, 12, 23, 14, 51, 50, tzinfo=timezone.utc)


def case(points, end=10):
    def t(s):
        return T + timedelta(seconds=s)
    bids = [(t(s), Decimal(b)) for s, b in points]
    journal = [(at, t(-30), "bid") for at, _ in bids]
    book = dict(first_price_ready=dict(frozen_utc=T.isoformat(), bid_cents=928, ask_cents=929),
                observed_path=dict(stop_cents=900, extension_cents=9))
    return breakout_review(book, bids, journal, t(end))


def test_risk_before_failure_and_reclaim_after_rejection():
    base = [(-1, 935), (-.5, 927)]
    path = base + [(.81, 919), (1.2, 923), (1.7, 926)]
    x = case(path)
    assert x["entry"] == case(base)["entry"]
    assert x["entry"]["liquidity"] == "STRESSED"
    assert x["state"] == "LOST_LEVEL" and x["loss_after_s"] == .81
    assert x["reentry"] == "RECLAIM_RISK_BLOCKED" and not x["execution_allowed"]
    assert case(path, end=.8)["state"] == "NO_FIRST_SECOND_BID"


def test_no_reentry_on_stop_gap_or_burst():
    start = [(-.6, 927), (-.2, 928), (.8, 919)]
    assert case(start+[(1, 900), (1.2, 922)])["reentry"] == "STOP_INVALIDATED"
    assert case(start+[(3, 923)])["reentry"] == "UNVERIFIED"
    assert case(start+[(1, 921), (1.001, 925)])["reentry"] == "WAIT_FOR_RECLAIM"
    assert case(start+[(1, 921), (1.3, 925)])["reentry"] == "RECLAIM_REQUIRES_FLAT_AND_RISK_REVIEW"
