"""Only ordered observations can demonstrate a post-break flush and recovery."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


class QuickReversalTest(TestCase):
    def pair(self, second, first=(4.8, 5.2, 4.7, 5.1), volume=100):
        stream = ClosedTradeStream("XYZ", 42, 1, 2)
        candles = [(4, 5, 4, 5)]*2 + [(5, 5, 4.5, 4.8)]*2 + [first, second]
        for i, prices in enumerate(candles):
            t = 1800000000 + i*5
            at = datetime.fromtimestamp(t+5, timezone.utc).isoformat()
            receipt = stream.push(1, 2, t, *prices, volume if i == 5 else 100, at)
        return receipt

    def test_first_half_ambiguity_does_not_produce_a_probe(self):
        r = self.pair((5, 5, 5, 5), first=(4.8, 5.2, 4.3, 5.1))
        self.assertIsNone(r["first_pullback_probe"])
        self.assertIsNone(r["pullback_at_10s"])
        self.assertEqual(r["reversal_study"]["status"], "UNRESOLVED_FIRST_HALF_ORDER")

    def test_second_half_cannot_change_earlier_evidence(self):
        probe = self.pair((5, 5, 5, 5))["first_pullback_probe"]
        for prices, expected in [
                ((5, 5, 4, 4.8), "RECLAIMED_BASE"),
                ((5, 5.3, 4, 5.1), "RECLAIMED_ABOVE_HIGH"),
                ((4.2, 4.8, 4, 4.2), "RECLAIM_FAILED"),
                ((5, 5, 4, 4.2), "BREACH_RECLAIM_UNRESOLVED"),
                ((4.2, 4.5, 4, 4.2), "BREACH_ONLY")]:
            with self.subTest(prices=prices):
                r = self.pair(prices)
                self.assertEqual(r["first_pullback_probe"], probe)
                self.assertEqual(r["pullback_at_10s"], "BASE_BROKEN")
                study = r["reversal_study"]
                self.assertEqual(study["status"], expected)
                self.assertEqual(study["evaluated_utc"], r["received_utc"])
                self.assertFalse(study["execution_allowed"])

    def test_no_warning_on_touch_or_idle_half(self):
        self.assertIsNone(self.pair((5, 5, 4.5, 4.6))["reversal_study"])
        self.assertIsNone(self.pair((5, 5, 4, 4.6), volume=0)["reversal_study"])
