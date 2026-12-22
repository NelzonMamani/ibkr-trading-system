"""An intrabar observation must never become an executable trigger."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


class IntrabarTest(TestCase):
    def setUp(self):
        self.stream = ClosedTradeStream("XYZ", 42, 9, 71)

    def bar(self, t, prices, volume=100, lag=0):
        clock = datetime.fromtimestamp(1800000000+t+5+lag, timezone.utc)
        return self.stream.push(9, 71, 1800000000+t, *prices, volume, clock.isoformat())

    def setup_pullback(self):
        for t, prices in [(0, (4, 5, 4, 5)), (10, (5, 5.1, 4.5, 4.7)),
                          (20, (4.7, 4.8, 4.6, 4.65))]:
            self.bar(t, prices)
            self.bar(t+5, prices)

    def test_break_preserved_on_reversal_and_duplicate_suppressed(self):
        self.setup_pullback()
        self.bar(30, (4.7, 4.81, 4.65, 4.75))
        reversal = (4.75, 4.75, 4.25, 4.3)
        receipt = self.bar(35, reversal)
        study = receipt["first_pullback_probe"]
        self.assertEqual(study["reference_high"], 4.8)
        self.assertEqual(study["pullback_low"], 4.5)
        self.assertEqual(study["red_bars"], 2)
        self.assertEqual(study["observed_utc"], receipt["components"][0]["received_utc"])
        self.assertFalse(study["held_above_at_5s"])
        self.assertFalse(study["execution_allowed"])
        self.assertIsNone(self.bar(35, reversal))

    def test_failed_break_cannot_rearm_same_leg(self):
        self.setup_pullback()
        self.bar(30, (4.7, 4.81, 4.65, 4.81))
        first = self.bar(35, (4.81, 4.81, 4.6, 4.6))
        self.assertTrue(first["first_pullback_probe"]["held_above_at_5s"])
        self.bar(40, (4.6, 5, 4.6, 5))
        self.assertIsNone(self.bar(45, (5, 5, 5, 5))["first_pullback_probe"])

    def test_no_touch_gap_support_breach_stale_idle_or_late_cross(self):
        for prices, volume, lag, t in [
                ((4.7, 4.8, 4.6, 4.8), 10, 0, 30),
                ((4.81, 5, 4.8, 5), 10, 0, 30),
                ((4.7, 5, 4.49, 5), 10, 0, 30),
                ((4.7, 5, 4.6, 5), 10, 5, 30),
                ((4.7, 5, 4.6, 5), 0, 0, 30),
                ((4.7, 5, 4.6, 5), 10, 0, 40)]:
            with self.subTest(case=(prices, volume, lag, t)):
                self.setUp()
                self.setup_pullback()
                self.bar(t, prices, volume, lag)
                receipt = self.bar(t+5, (4.75, 5, 4.7, 5))
                self.assertIsNone(receipt["first_pullback_probe"])
