"""Cost-cover arithmetic includes adverse entry and exit prices."""
import unittest

from research.ross_entry.costs import (
    CASH, Mark, adverse, breakeven, budget, fee100, net100, offer,
)


class EntryCostRoomTests(unittest.TestCase):
    def test_old_false_positive_does_not_cover_round_trip(self):
        mark = Mark(340, 341, 400, 100, 330, 100_000_000)
        n, limit, *_ = offer(mark, CASH, 4, 2)
        # The former calculation omitted the modeled purchase friction.
        old = next(r for r in range(1, 201)
                   if net100(n, limit, mark.bid + r - adverse(mark.bid + r, 2)) > 0)
        bid = mark.bid + old
        self.assertGreater(net100(n, limit, bid - adverse(bid, 2)), 0)
        self.assertLessEqual(net100(n, limit + adverse(limit, 2),
                                    bid - adverse(bid, 2)), 0)
        self.assertLess(budget(mark, old, 4), 4)
        self.assertGreater(breakeven(mark, 4), old)

    def test_exact_projected_cost_and_maximum_affordable_pad(self):
        # Vary price, quantity, spread, stop risk, cap and source price step.
        # Independent formula for the two adverse prices and both commissions.
        for bid in (100, 199, 340, 998, 999, 1000, 1001, 1998):
            for depth in (20, 100, 400, 4000):
                for spread in (1, 2):
                    for distance in (1, 12, 30):
                        mark = Mark(bid, bid + spread, depth, depth,
                                    bid - distance, 100_000_000)
                        floors = {}
                        for pad in range(1, 5):
                            plan = offer(mark, CASH, pad, 2)
                            if plan is None:
                                self.assertIsNone(breakeven(mark, pad))
                                continue
                            n, limit, *_ = plan
                            paid = limit + max(1, (limit + 999) // 1000) + 2
                            def value(rise):
                                raw = bid + rise
                                sold = max(1, raw - max(1, (raw + 999) // 1000) - 2)
                                return (sold-paid)*n*100 - min(n*paid, max(10000,50*n)) - min(n*sold,max(10000,50*n))
                            expected = next(r for r in range(1,201) if value(r)>0)
                            self.assertEqual(breakeven(mark,pad),expected)
                            self.assertLessEqual(value(expected-1),0)
                            self.assertGreater(value(expected),0)
                            floors[pad] = expected
                        for rise in (0, 3, 8, 12, 25, 45, 100):
                            for cap in range(1,5):
                                expected=max((pad for pad,r in floors.items()
                                              if pad<=cap and rise>=r),default=0)
                                self.assertEqual(budget(mark,rise,cap),expected)


if __name__ == '__main__':
    unittest.main()
