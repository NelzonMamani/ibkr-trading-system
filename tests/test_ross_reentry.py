"""Synthetic, offline decision tests. No capture, connection or account required."""

import unittest
from dataclasses import replace

from research.ross_entry.reentry import ReentryReview, window
from research.ross_entry.selection import M


T = 40 * M


def quote(offset=0, bid=200, width=1, channel=9):
    at = T + offset
    return [at, at // M * M, 1, channel, bid, bid + width, 500, 400, True, False]


def surge():
    return [quote(-2 * M, 190, 3), quote(-M, 196, 5), quote()]


class QuoteHistory(unittest.TestCase):
    def test_only_published_updates_current_subscription_and_open_left_boundary(self):
        expected = window(surge(), T)
        tape = [quote(-3 * M, 90), quote(-2_500_000, 80, channel=8)] + surge()
        tape.append(quote(1, 120))
        self.assertEqual(window(tape, T), expected)
        self.assertEqual(expected.rise, 10)
        self.assertEqual(expected.wide_updates, 2)
        self.assertEqual(expected.updates, 3)
        self.assertEqual(expected.widest, 5)

    def test_locked_missing_stale_and_duplicate_last_quote(self):
        for tape in ([], [quote(1)], [quote(-500_001)], [quote(width=0)],
                     [quote(), quote()], [quote(-1, 200), quote(0, 198, -1)]):
            with self.subTest(tape=tape):
                self.assertIsNone(window(tape, T))

    def test_source_time_and_depth(self):
        for column, value in ((1, T + 1), (1, T - 2 * M - 1), (6, 0), (7, -1), (8, False)):
            last = quote()
            last[column] = value
            self.assertIsNone(window([last], T))

    def test_silence_includes_both_ends_and_interior(self):
        self.assertEqual(window([quote(-300_000)], T).silence_us, 700_000)
        tape = [quote(-900_000), quote(-150_000, 201)]
        self.assertEqual(window(tape, T).silence_us, 750_000)
        self.assertTrue(window(tape, T).bid_changed)
        self.assertEqual(window([quote(-750_000), quote(-450_000)], T).silence_us, 450_000)


class Repeats(unittest.TestCase):
    def setUp(self):
        self.state = ReentryReview()
        self.book = window(surge(), T)

    def review(self, dt=0, *, session="D1", contract=7, paid=201, net=1, probe=False, **fields):
        return self.state.assess(
            session, contract, replace(self.book, at=T + dt, **fields),
            paid_limit=paid, realized_net=net, one_share_probe=probe,
        )

    def test_only_after_prior_net_gain_and_with_an_ask_cap(self):
        self.assertTrue(self.review(net=0).keep)
        self.assertTrue(self.review(1, net=-1).keep)
        self.assertTrue(self.review(2, paid=202).keep)
        self.assertTrue(self.review(3, wide_updates=1, updates=2).keep)
        self.assertTrue(self.review(4, rise=9).keep)
        result = self.review(5)
        self.assertEqual(result.reason, "EXTENDED_AFTER_GAIN")
        self.assertEqual(result.restricted_until, T + 5 + 1800 * M)

    def test_contract_and_trading_date_are_isolated(self):
        self.assertFalse(self.review().keep)
        self.assertTrue(self.review(1, contract=8, net=0, widest=6).keep)
        self.assertTrue(self.review(1, session="D2", net=0, widest=6).keep)
        self.assertEqual(self.review(1, net=0, widest=6).reason, "AWAIT_RECOVERY")

    def test_recovery_does_not_clear_the_timer(self):
        self.review()
        self.assertFalse(self.review(1, pullback=2, rise=8).keep)
        self.assertFalse(self.review(2, widest=6, rise=8).keep)
        self.assertTrue(self.review(3, pullback=1, widest=5, rise=8).keep)
        self.assertFalse(self.review(1800 * M - 1, pullback=2, rise=8).keep)
        self.assertTrue(self.review(1800 * M, pullback=2, rise=8).keep)

    def test_new_extension_restarts_clock(self):
        self.review()
        again = self.review(M)
        self.assertEqual(again.restricted_until, T + 1801 * M)
        self.assertFalse(self.review(1800 * M, rise=0, widest=6).keep)

    def test_quiet_flat_probe_needs_recent_evidence(self):
        self.assertTrue(self.review(paid=202, probe=True, silence_us=600_000).keep)
        self.assertEqual(self.review(1, paid=202, probe=True, silence_us=600_001).reason,
                         "QUIET_BOOK")
        self.assertTrue(self.review(2, paid=202, probe=True, bid_changed=True).keep)
        self.assertTrue(self.review(3, paid=202).keep)

    def test_discount_is_inclusive_at_one_percent(self):
        self.assertTrue(self.review(paid=199, ask=200, bid=199).keep)
        self.assertEqual(self.review(1, paid=198, ask=200, bid=199).reason, "DEEP_DISCOUNT")

    def test_repeated_or_reversed_decisions_raise(self):
        self.review()
        for dt in (0, -1):
            with self.assertRaises(ValueError):
                self.review(dt)

    def test_rejects_mistyped_or_missing_inputs(self):
        for kwargs in ({"contract": True}, {"session": ""}, {"paid": -2}, {"net": 0.1}):
            with self.assertRaises(ValueError):
                self.review(**kwargs)
        with self.assertRaises(ValueError):
            self.state.assess("D1", 7, None, paid_limit=201, realized_net=0)
        self.assertTrue(self.review(net=0).keep)
