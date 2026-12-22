"""P01 daily volume clocks must bind to a single New York trading date."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase

from src.strategies.ross_momentum.observer_volume import calibration_history_valid, prioritize_daily


class SessionVolumeGuard(TestCase):
    def valid(self, start, day):
        end = start + timedelta(seconds=2)
        receipt = dict(kind="daily", state="COMPLETE", duration="35 D", what="TRADES",
                       bar_size="1 day", use_rth=1, format_date=1, requested_utc=start.isoformat(),
                       ended_utc=end.isoformat(), items=[dict(date=day, volume=100, received_utc=end.isoformat())])
        return calibration_history_valid(receipt, int(start.timestamp() - 60) * 10**9)

    def test_delayed_open_receipt_does_not_upgrade_a_premarket_request(self):
        for month, day, utc_hour in ((12, 22, 14), (7, 6, 13)):
            opened = datetime(2026, month, day, utc_hour, 30, tzinfo=timezone.utc)
            label = opened.strftime("%Y%m%d")
            self.assertTrue(self.valid(opened, label))
            self.assertFalse(self.valid(opened - timedelta(seconds=1), label))

    def test_only_new_york_midnight_changes_the_date(self):
        utc = datetime(2026, 12, 22, tzinfo=timezone.utc)
        self.assertTrue(self.valid(utc - timedelta(seconds=1), "20261221"))
        self.assertFalse(self.valid(utc + timedelta(hours=5, seconds=-1), "20261221"))

    def test_retained_preparation_clocks_cannot_promote_a_queued_daily(self):
        now = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
        contract = SimpleNamespace(symbol="XYZ", conId=1)
        for frame_age, tick_age, expected in ((1, 1, "daily"), (2, 1, "minute"), (1, 2, "minute")):
            frames = [(now - timedelta(seconds=age), {"XYZ": 10}, ("XYZ", "20261221", 50))
                      for age in (frame_age, 0)]
            sample = dict(symbol="XYZ", con_id=1, raw_volume_received_utc=(now - timedelta(seconds=tick_age)).isoformat())
            meta = dict(calibrations={}, capture_start_utc=(now - timedelta(seconds=1)).isoformat())
            queue = [(kind, contract, 1, "scan") for kind in ("minute", "daily")]
            prioritize_daily([(1, contract)], queue, [], {1: [dict(first_complete=sample)]},
                             frames, meta, now, "scan")
            self.assertEqual(queue[0][0], expected)
            self.assertEqual(len(queue), 2)
