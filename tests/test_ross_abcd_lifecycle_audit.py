from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy
from unittest import TestCase


audit = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                            "tools/ross/audit_abcd_lifecycle.py"))["audit_lifecycle"]
BASE = datetime(2026, 12, 22, 12, 34, 30, tzinfo=timezone.utc)
KEY = dict(symbol="ABC", con_id=42, request_id=10, connection_epoch=1, execution_allowed=False)


def iso(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat()


def traded(end, close, volume="200"):
    return [dict(KEY, kind="TRADES_5S", start=str(int(BASE.timestamp()) + i),
                 received_utc=iso(i+5.2), volume=volume, ohlc=[close]*4)
            for i in (end-10, end-5)]


def signal(end, stop=223):
    event = dict(family="ABCD", timeframe="10s", trigger_cents=234, stop_cents=stop,
                 event_id=f"42:ABCD:10s:{int(BASE.timestamp())+end}", bar_close_utc=iso(end))
    return dict(KEY, kind="CHART_REVIEW", risk_off=[], triggers=[event], bar_close_utc=iso(end),
                decision_utc=iso(end+.3), finished_utc=iso(end+.4))


class LifecycleTest(TestCase):
    def setUp(self):
        self.start = traded(10, 2.33) + traded(20, 2.37) + [signal(20)]

    def test_vbio_retest_has_traded_reset_and_no_order_authority(self):
        path = self.start + traded(30, 2.31) + traded(40, 2.3303) + traded(50, 2.35)
        first, repeat = audit(path + [signal(50), signal(50)])
        self.assertEqual(first["state"], "FIRST_OBSERVED_CROSS")
        self.assertEqual(repeat["state"], "TRADED_RECROSS")
        self.assertEqual(repeat["seconds_since_prior"], 30)
        self.assertEqual(repeat["reset_utc"], iso(30))
        self.assertFalse(repeat["execution_allowed"])

    def test_gap_or_idle_invalidates_path(self):
        for gap in ([], traded(30, 2.31, "0")):
            event = audit(self.start + gap + traded(40, 2.34) + traded(50, 2.35) + [signal(50)])[-1]
            self.assertEqual(event["state"], "RESET_PATH_INCOMPLETE")

    def test_carried_close_and_prior_missing(self):
        self.assertEqual(audit(self.start + traded(30, 2.38) + [signal(30)])[-1]["state"],
                         "NO_FRESH_CROSS")
        self.assertEqual(audit(traded(20, 2.35) + [signal(20)])[0]["state"],
                         "NO_CONTIGUOUS_TRADED_PAIR")

    def test_cancel_and_veto(self):
        for guard in (dict(KEY, kind="CANCEL"), dict(KEY, kind="IB_ERROR")):
            self.assertEqual(audit(self.start[:-1] + [guard, signal(20)])[0]["state"], "RETIRED_OR_VETOED")
        self.assertEqual(audit(self.start[:-1] + [dict(signal(20), risk_off=["HALT"])])[0]["state"],
                         "RETIRED_OR_VETOED")

    def test_reject_conflicting_identity_or_expired_review(self):
        with self.assertRaises(ValueError):
            audit(self.start + [signal(20, stop=220)])
        with self.assertRaises(ValueError):
            audit(self.start[:-1] + [dict(signal(20), finished_utc=iso(30))])

    def test_late_bar_unavailable_at_decision(self):
        self.start[-2]["received_utc"] = iso(20.35)
        self.assertEqual(audit(self.start)[0]["state"], "NO_CONTIGUOUS_TRADED_PAIR")
