"""Cancellation boundaries, synthetic normalized quotes and integer prices."""

import unittest

from research.ross_entry.cancellation import possible_late_fill
from research.ross_entry.selection import M


T = 100 * M + M // 2


def book(lag, bid=200, ask=201, size=100, valid=True, subscription=1):
    t = T + lag
    return [t, t // M * M, 7, subscription, bid, ask, 100, size, valid, False]


def check(*updates, **changes):
    params = dict(shares=1, stop=198, paid_limit=202, first_only=False)
    return possible_late_fill([book(0), *updates], T, **{**params, **changes})


class Cancellation(unittest.TestCase):
    def test_reopened_offer_and_deadline(self):
        lock = book(400_000, ask=200, valid=False)
        result = check(lock, book(899_999))
        self.assertEqual(result.reason, "BOOK")
        self.assertEqual(result.cancel_at, T + 400_000)
        self.assertFalse(result.stop_touched)
        self.assertIsNone(check(lock, book(900_000)))

    def test_stop_at_entry_requires_both_clocks(self):
        first = book(500_000, bid=198)
        self.assertTrue(check(first).stop_touched)
        self.assertIsNone(check(book(499_999, bid=198)))
        stale = book(550_000, bid=198)
        stale[1] -= M
        self.assertIsNone(check(stale))
        self.assertIsNone(check(first, cancel_delay_us=0))

    def test_no_earlier_interruption_no_late_offer(self):
        self.assertIsNone(check(book(500_000)))
        self.assertIsNone(check(book(500_000), book(700_000, bid=198)))

    def test_price_depth_replacement_and_fill_style(self):
        crossed = book(510_000, bid=198, ask=205)
        self.assertIsNone(check(crossed, book(600_000), first_only=True))
        self.assertIsNone(check(crossed, book(600_000), extra_cents=1))
        self.assertIsNone(check(crossed, book(600_000, size=1), shares=2))
        self.assertIsNone(check(crossed, book(600_000, subscription=2)))
        self.assertTrue(check(crossed, book(600_000)).stop_touched)

    def test_ties_and_reversed_timestamps(self):
        a = book(700_000, bid=198)
        self.assertIsNone(check(a, a))
        self.assertIsNone(check(a, book(600_000)))
        old = book(800_000)
        old[1] -= M
        self.assertIsNone(check(book(600_000, valid=False), old))

    def test_gap_is_detected_only_at_next_receipt(self):
        hit = check(book(2_600_000))
        self.assertEqual((hit.reason, hit.cancel_at, hit.received),
                         ("GAP", T + 2_600_000, T + 2_600_000))
        self.assertIsNone(check(book(3_000_001)))
        self.assertIsNone(check(book(2_600_000, valid=False)))

    def test_invalid_assumptions(self):
        for values in ({"shares": 0}, {"cancel_delay_us": -1}, {"stop": 200},
                       {"minimum_delay_us": 499_999}, {"extra_cents": -1}):
            with self.assertRaises(ValueError):
                check(**values)
