from datetime import datetime, timedelta, timezone
import json
import pytest

from tools.ross.adaptive_trail import AdaptiveTrail
from tools.ross.paper_bid_review import ReceiptStudy
from tools.ross.setup_exits import bid_grid

T = datetime(2026, 12, 23, tzinfo=timezone.utc)


def feed(values):
    trail = AdaptiveTrail(T, 100, 90)
    for n, value in enumerate(values, 1):
        trail.bid(T+timedelta(seconds=n), value)
    return trail


def test_equal_peak_and_regime_higher_volatility_leaves_more_room():
    quiet = feed([108, 109, 110])
    fast = feed([100, 105, 110])
    assert quiet.changes[-1]["regime"] == fast.changes[-1]["regime"] == "RISING"
    assert quiet.active > fast.active
    assert quiet.active < 110


def test_reversal_tightens_before_next_bid_and_never_reprices_exit():
    a = feed([110, 111, 112, 111, 110])
    assert a.changes[-1]["regime"] == "FADING"
    stops = [v["stop"] for v in a.changes]
    assert stops == sorted(set(stops))
    assert all(v["stop"] < v["bid"] for v in a.changes)
    prior = a.active
    a.bid(T+timedelta(seconds=7), 94)
    assert a.active == prior
    assert a.snapshot()["gross_cents"] == -6
    frozen = a.snapshot()
    a.bid(T+timedelta(seconds=8), 150)
    assert frozen == a.snapshot()


def test_gap_reset_retains_protection_and_censors_result():
    a = feed([105, 110, 115])
    stop = a.active
    a.bid(T+timedelta(seconds=6), 140)
    assert a.resets == 1 and a.active == stop
    a.bid(T+timedelta(seconds=7), stop-2)
    assert a.snapshot()["state"] == "GAPPED"
    assert a.snapshot()["exit_bid"] == stop-2


def test_same_second_callbacks_cannot_warm_the_trail():
    a = feed([])
    for i in range(1, 51):
        a.bid(T+timedelta(milliseconds=i), 100+i)
    assert not a.changes
    a.bid(T+timedelta(milliseconds=70), 89)
    assert a.snapshot()["reason"] == "INITIAL_STOP"


def test_horizon_and_partial_path():
    a = feed([104,105])
    assert a.snapshot()["state"] == "INCOMPLETE"
    a.bid(T+timedelta(seconds=120), 130)
    assert a.snapshot()["reason"] == "TIMEOUT" and not a.changes
    b = feed([])
    b.bid(T+timedelta(seconds=151), 120)
    assert b.snapshot()["gross_cents"] is None


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
def test_bad_quotes(bad):
    a = feed([100])
    with pytest.raises(ValueError):
        a.bid(T+timedelta(seconds=2), bad)
    with pytest.raises(ValueError):
        a.bid(T, 100)


def test_same_rule_on_receipt_and_replay():
    held = ReceiptStudy(T,"1.00","0.10")
    bids = [(T+timedelta(seconds=i), p) for i,p in enumerate((101,108,115,110,95),1)]
    for at, price in bids:
        held.observe(at,price,"bid")
    expected = bid_grid(T,100,90,bids)["ADAPTIVE_TRAIL"]
    assert held.report(bids[-1][0])["adaptive_trail"] == expected
    assert not expected["execution_allowed"] and not expected["fill_inferred"]
    json.dumps(expected,allow_nan=False)
