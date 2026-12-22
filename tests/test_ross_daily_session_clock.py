"""Session boundaries for the native TWS daily calibration witness."""
import unittest
from datetime import datetime, timezone

from src.strategies.ross_momentum.observer_volume import calibration_history_valid


class DailySessionValidity(unittest.TestCase):
    def accepts(self, at, day):
        epoch = int(at.timestamp() - 60) * 10**9
        stamp = at.isoformat()
        receipt = dict(kind="daily", state="COMPLETE", duration="35 D", bar_size="1 day",
                       what="TRADES", use_rth=1, format_date=1, requested_utc=stamp,
                       ended_utc=stamp, items=[dict(received_utc=stamp, date=day, volume="500")])
        return calibration_history_valid(receipt, epoch)

    def test_weekends_and_future_sessions_cannot_supply_calibration(self):
        at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        for day in ("20261219", "20261220", "20261222", "20260230", "2026-12-18"):
            with self.subTest(day=day):
                self.assertFalse(self.accepts(at, day))
        for day in ("20261218", "20261221"):
            self.assertTrue(self.accepts(at, day))

    def test_midnight_utc_is_still_previous_new_york_evening(self):
        at = datetime(2026, 12, 22, 0, 5, tzinfo=timezone.utc)
        self.assertFalse(self.accepts(at, "20261222"))
        self.assertTrue(self.accepts(at, "20261221"))

    def test_current_partial_daily_bar_requires_regular_open_across_dst(self):
        for month, day, hour in ((12, 21, 14), (7, 6, 13)):
            at = datetime(2026, month, day, hour, 30, tzinfo=timezone.utc)
            label = at.strftime("%Y%m%d")
            self.assertFalse(self.accepts(at.replace(minute=29), label))
            self.assertTrue(self.accepts(at, label))
