"""Synthetic evidence tests. No broker, real stock symbol, or external data."""
import unittest
from dataclasses import FrozenInstanceError, replace
from research.ross_entry.post_sale_reset import Bar, Quote, SettledPrimarySale, assess_reset, earned_risk_room

M = 1_000_000


class ResetTests(unittest.TestCase):
    def setUp(self):
        self.bars = tuple(Bar(i*5*M, i*5*M+1, 11, 7, 'session', cl, hi, lo)
                          for i, (cl, hi, lo) in enumerate([
                              (99, 100, 98), (103, 104, 99), (106, 108, 103),
                              (104, 106, 103), (100, 102, 98), (104, 105, 99),
                              (105, 106, 104), (107, 108, 105)], start=21))
        self.now = 140*M+200_000
        self.quote = Quote(self.now-100_000, self.now-180_000, 9, 7, 'session', 109, 111)
        self.previous = SettledPrimarySale('session', 7, 99*M, 10_000, 10_000, 10_000)
        self.params = dict(now_us=self.now, session='session', contract=7,
                           min_delay_us=30*M, max_spread=2, min_recovery=.65,
                           protected_bps=7500, budget_bps=2500, max_risk=20_000)

    def assess(self, bars=None, quote=None, previous=None, **overrides):
        return assess_reset(self.bars if bars is None else bars,
                            self.quote if quote is None else quote,
                            self.previous if previous is None else previous,
                            **dict(self.params, **overrides))

    def test_valid_ordered_reset_and_no_order_permission(self):
        r = self.assess()
        self.assertIsNotNone(r)
        self.assertLess(r.peak_us, r.trough_us)
        self.assertEqual((r.peak, r.trough, r.risk_room), (108, 98, 2500))
        self.assertTrue(r.latest_bar_reclaimed and r.previous_peak_reclaimed)
        self.assertFalse(r.order_allowed)
        # CPython 3.12 raises ValueError; 3.13 raises TypeError for init=False.
        with self.assertRaises((ValueError, TypeError)):
            replace(r, order_allowed=True)
        with self.assertRaises(FrozenInstanceError):
            r.order_allowed = True
        self.assertFalse(r.order_allowed)

    def test_future_bar_publication(self):
        self.assertIsNone(self.assess(bars=(*self.bars[:-1], replace(self.bars[-1], published_us=self.now+1))))

    def test_late_or_future_sale(self):
        self.assertIsNone(self.assess(previous=replace(self.previous, received_us=self.now)))
        self.assertIsNone(self.assess(previous=replace(self.previous, received_us=100*M+1)))

    def test_wrong_contract_or_session(self):
        self.assertIsNone(self.assess(contract=8))
        self.assertIsNone(self.assess(session='other'))
        self.assertIsNone(self.assess(quote=replace(self.quote, contract=8)))
        self.assertIsNone(self.assess(bars=(*self.bars[:-1], replace(self.bars[-1], session='other'))))

    def test_sparse_or_wrong_subscription(self):
        self.assertIsNone(self.assess(bars=self.bars[:-1]))
        self.assertIsNone(self.assess(bars=(*self.bars[:-1], replace(self.bars[-1], subscription=8))))
        self.assertIsNone(self.assess(bars=(*self.bars[:-1], replace(self.bars[-1], end_us=self.bars[-1].end_us-1))))

    def test_stale_or_wide_quote(self):
        self.assertIsNone(self.assess(quote=replace(self.quote, received_us=self.now-500_001, source_us=self.now-600_000)))
        self.assertIsNone(self.assess(quote=replace(self.quote, ask=self.quote.bid+3)))

    def test_no_completed_reclaim(self):
        self.assertIsNone(self.assess(quote=replace(self.quote, bid=104, ask=106)))

    def test_prior_highwater_cap(self):
        self.assertEqual(self.assess(previous=replace(self.previous, realized=9000)).risk_room, 1500)
        self.assertIsNone(self.assess(previous=replace(self.previous, realized=7000)))

    def test_not_profitable(self):
        self.assertIsNone(self.assess(previous=replace(self.previous, net=0)))

    def test_invalid_capacity_inputs(self):
        self.assertIsNone(self.assess(protected_bps=10001))
        self.assertIsNone(self.assess(previous=replace(self.previous, highwater=9999)))

    def test_floor_rounds_up(self):
        self.assertEqual(earned_risk_room(101,101,protected_bps=7500,budget_bps=10000,maximum=1000),25)
        self.assertEqual(earned_risk_room(101,101,protected_bps=0,budget_bps=2500,maximum=10),10)
        with self.assertRaises(ValueError):
            earned_risk_room(100,99,protected_bps=7500,budget_bps=2500,maximum=1000)


if __name__ == '__main__':
    unittest.main(verbosity=2)
