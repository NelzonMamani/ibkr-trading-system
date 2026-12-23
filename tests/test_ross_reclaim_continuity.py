"""P01 setup diagnostic consistency with Engine 2 and the ABCD reset audit."""

from test_setup_progress_local import run, utc


def test_idle_ten_seconds_cannot_bridge_reclaim():
    event = run([0.92, 0, 0, 0, 1.01, 0] + [0] * 6)
    assert event["state"] == "COMPLETE"
    assert event["first_reclaim_s"] is None
    assert event["idle_10s"] == 4
    assert event["first_reclaim_available_utc"] is None


def test_new_traded_retest_after_silence_can_reclaim():
    event = run([0.95, 0, 0, 0, 1.02, 0, 1.0, 0, 1.03, 0, 0, 0])
    assert event["first_reclaim_s"] == 50
    assert event["first_reclaim_available_utc"] == utc(50)


def test_invalid_half_blocks_claim():
    for value in ("0.5", "Infinity", True, "1000000000000000"):
        event = run([0.95, 0, 1.02, 0] + [0] * 8, [(3, dict(volume=value))])
        assert event["state"] == "UNVERIFIED_BAR"
        assert event["first_reclaim_s"] is None


def test_regressing_receipt_order_rejected():
    from src.strategies.ross_momentum.setup_progress import _trace
    from datetime import datetime

    samples = {
        i: ((95,) * 4, 1, datetime.fromisoformat(utc(t)))
        for i, t in [(0, 5), (5, 19), (10, 15), (15, 20)]
    }
    assert _trace(samples, 0, dict(trigger_cents=100, stop_cents=90), 60)["state"] == "UNVERIFIED_BAR"
