"""Research-only structural retention, using synthetic contiguous trades."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


class RetentionTest(TestCase):
    def record(self, floor=5, finish=6, missing=None, higher=True, peak=7, red_high=6.5):
        stream = ClosedTradeStream("XYZ", 42, 9, 71)
        origin = 1800000000

        def send(second, prices):
            at = origin + second
            when = datetime.fromtimestamp(at+5, timezone.utc).isoformat()
            return stream.push(9, 71, at, *prices, 100, when)

        # Confirmed 1m pivots at 2 and 6, established by minutes 4 and 8.
        for minute, low in enumerate([4, 3, 2, 3, 4, 4, 3 if higher else 2, 4, 4, 4]):
            for second in range(0, 60, 5):
                if minute != missing:
                    h = peak if minute == 9 else 6
                    send(60*minute+second, (4, h, low, h))
        for t in [600, 605]:
            send(t, (red_high, red_high, floor, 5.9))
        send(610, (6, 7.5, 6, 7))
        return send(615, (7, max(7, finish), min(7, finish), finish))

    def test_half_is_not_strictly_below_half(self):
        for price, state in [(4.9, "BELOW_HALF"), (5, "AT_HALF"), (5.1, "ABOVE_HALF"),
                             (2.9, "PIVOT_BROKEN")]:
            p = self.record(floor=price)["first_pullback_probe"]
            self.assertFalse(p["execution_allowed"])
            leg = p["retention"]["1m"]
            self.assertEqual(leg["status"], state)
            self.assertEqual((leg["impulse_low"], leg["impulse_high"]), (3, 7))
            self.assertAlmostEqual(leg["retained_fraction"], (price-3)/4)
            self.assertNotIn("retained_fraction", p["retention"]["5m"])

    def test_no_unsupported_rearm(self):
        for kwargs, reason in [({"missing": 5}, "MISSING_PIVOTS"),
                               ({"higher": False}, "NO_HIGHER_LOW"),
                               ({"peak": 6}, "NO_FRESH_HIGH"),
                               ({"red_high": 7.1}, "HIGH_DURING_PULLBACK")]:
            p = self.record(**kwargs)["first_pullback_probe"]
            self.assertEqual(p["retention"]["1m"]["status"], reason)
            self.assertNotIn("retained_fraction", p["retention"]["1m"])

    def test_outcome_is_separate_from_intrabar_evidence(self):
        rows = [self.record(finish=p) for p in (7, 6.5, 4.9)]
        self.assertEqual([x["pullback_at_10s"] for x in rows],
                         ["CLOSED_ABOVE", "REJECTED", "BASE_BROKEN"])
        self.assertEqual(rows[0]["first_pullback_probe"], rows[2]["first_pullback_probe"])
