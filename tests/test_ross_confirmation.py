"""Synthetic offline checks for pressure sampling and delayed eligibility."""

import unittest

from research.ross_entry.confirmation import confirm_entry, pressure
from research.ross_entry.selection import M


T = 50 * M


def quote(offset, *, lag=0, bid=200, width=1, bs=100, offers=200, sub=2):
    receipt = T + offset
    return [receipt, receipt - lag, 1, sub, bid, bid + width, bs, offers, True, 0]


def plan(tape, **kwargs):
    args = dict(shares=2, stop=193, allowance=4)
    args.update(kwargs)
    return confirm_entry(tape, T, **args)


def lagged():
    return quote(-125_000, lag=M + 1)


def retrace(width=6):
    return [
        quote(-3 * M, bid=198),
        quote(-2_500_000, bid=201, width=width),
        quote(-2 * M),
        quote(-1_500_000),
        quote(-M),
        quote(-500_000),
        quote(-125_000),
    ]


class PressureTest(unittest.TestCase):
    def test_time_samples_and_receipt_counts_differ(self):
        tape = retrace()
        book = pressure(tape, T)
        self.assertEqual((book.samples, book.updates), (13, 7))
        self.assertEqual((book.rise, book.pullback), (2, 1))
        self.assertEqual((book.widest, book.width), (6, 1))
        self.assertAlmostEqual(book.mean_bid_share, 1 / 3)
        self.assertEqual(book, pressure(tape + [quote(1, bid=300, lag=100)], T))

    def test_invalid_and_replaced_books_leave_holes(self):
        prev = quote(-500_000, bid=250)
        for bad in ([quote(-250_000, sub=3)], [quote(-250_000, width=0)],
                    [quote(-250_000), quote(-250_000, bid=450)]):
            result = pressure([prev, *bad, quote(0)], T)
            self.assertEqual((result.samples, result.updates), (2, 2))
            self.assertEqual(result.pullback, 50)

    def test_reject_ambiguous_latest_and_stale_or_missing_decision(self):
        for tape in ([], [quote(1)], [quote(0), quote(0)],
                     [quote(-500_001)], [quote(0, lag=-1)],
                     [quote(-100_000, lag=1_900_001)], [quote(0, bs=0)]):
            with self.subTest(tape=tape):
                self.assertIsNone(pressure(tape, T))
                self.assertEqual(plan(tape).reason, "DECISION")
                self.assertIsNone(plan(tape).eligible_at)
        self.assertIsNotNone(pressure([quote(-500_000, lag=1_500_000)], T))

    def test_pressure_flags_do_not_implicitly_remove_a_qualified_plan(self):
        result = plan(retrace(5))
        self.assertTrue(result.pressure_veto)
        self.assertTrue(result.mixed_veto)
        self.assertEqual(result.reason, "UNCHANGED")
        self.assertFalse(plan(retrace(), allowance=1).pressure_veto)
        self.assertFalse(plan(retrace(), stop=197).pressure_veto)
        self.assertFalse(plan(retrace(), first_only=False).pressure_veto)
        tape = retrace()
        for row in tape:
            row[6] = row[7]
        self.assertTrue(plan(tape).pressure_veto)
        self.assertFalse(plan(tape).mixed_veto)

    def test_retrace_requires_history_and_width_strictly_above_allowance(self):
        self.assertFalse(plan(retrace(5)).held)
        self.assertTrue(plan(retrace(6)).held)
        self.assertFalse(plan([quote(-500_000, bid=201, width=6), quote(-125_000)]).held)
        tape = retrace()
        tape[-1] = quote(-124_999)
        self.assertFalse(plan(tape).held)

    def test_short_history_never_counts_stale_repeats_as_new_quotes(self):
        tape = [quote(-M, bid=205, width=8), quote(-500_000)]
        book = pressure(tape, T)
        self.assertEqual((book.samples, book.updates), (5, 2))
        self.assertFalse(book.enough_history)
        self.assertFalse(plan(tape).pressure_veto)
        self.assertFalse(plan(tape).held)

    def test_missing_fields_and_invalid_markers(self):
        for idx, value in ((1, None), (4, 2.0), (6, True), (8, 1)):
            row = quote(0)
            row[idx] = value
            self.assertEqual(plan([row]).reason, "DECISION")
        self.assertEqual(plan([quote(0)[:8]]).reason, "DECISION")


class TimingTest(unittest.TestCase):
    def test_old_book_and_source_lag_boundaries(self):
        self.assertTrue(plan([lagged()]).held)
        self.assertFalse(plan([quote(-125_000, lag=M)]).held)
        self.assertFalse(plan([quote(-124_999, lag=M + 1)]).held)
        self.assertFalse(plan([lagged()], first_only=False).held)

    def test_hold_charges_latency_after_review_keeps_original_expiry(self):
        tape = [lagged(), quote(250_000)]
        result = plan(tape)
        self.assertEqual(result.reason, "CONFIRMED")
        self.assertEqual(result.eligible_at, T + 750_000)
        self.assertEqual(result.expires_at, T + 3 * M)
        self.assertTrue(result.in_window(T + 750_000, T + 750_000))
        self.assertFalse(result.in_window(T + 750_000, T + 749_999))
        self.assertFalse(result.in_window(T + 750_000, T + 750_001))
        self.assertTrue(result.in_window(T + 3 * M, T + 3 * M))
        self.assertFalse(result.in_window(T + 3 * M + 1, T + 3 * M))
        self.assertFalse(result.in_window(T + 3 * M, T + 750_000))
        shifted = plan(tape, latency_us=501_000)
        self.assertFalse(shifted.in_window(T + M, T + 750_000))
        self.assertTrue(shifted.in_window(T + M, T + 751_000))
        expired = plan(tape, latency_us=2_750_001)
        self.assertEqual(expired.reason, "EXPIRED")
        self.assertIsNone(expired.eligible_at)

    def test_receipt_cutoff_is_inclusive_even_when_source_is_older(self):
        self.assertEqual(plan([lagged(), quote(250_001, lag=200_000)]).reason, "STALE")
        q = [lagged(), quote(250_000, lag=200_000)]
        self.assertEqual(plan(q).reason, "CONFIRMED")
        self.assertEqual(plan(q), plan(q + [quote(250_001, bid=100)]))

    def test_normalized_tuple_and_list_rows_can_share_a_subscription(self):
        self.assertEqual(plan([tuple(lagged()), quote(10)]).reason, "CONFIRMED")
        self.assertEqual(plan([lagged(), quote(10)[:8]]).reason, "BOOK")

    def test_minimum_latency_and_slot_edges(self):
        now = plan([quote(0)])
        self.assertTrue(now.in_window(T + 500_000, T + 500_000))
        self.assertFalse(now.in_window(T + 500_000, T + 499_999))
        edge = plan([lagged(), quote(10)], latency_us=2_750_000)
        self.assertTrue(edge.in_window(T + 3 * M, T + 3 * M))

    def test_bad_chain_and_stop_cannot_be_repaired_by_later_favorable_quote(self):
        for reason, updates in (
            ("STOP", [quote(10, bid=193)]),
            ("BOOK", [quote(10, width=0)]),
            ("BOOK", [quote(10, lag=-1)]),
            ("CHAIN", [quote(10, sub=3)]),
            ("CHAIN", [quote(10), quote(10)]),
            ("CHAIN", [quote(10), quote(11, lag=2)]),
        ):
            with self.subTest(reason=reason, updates=updates):
                result = plan([lagged(), *updates, quote(200_000)])
                self.assertEqual(result.reason, reason)
                self.assertFalse(result.in_window(T + M, T + M))

    def test_fresh_book_price_depth_and_size_boundaries(self):
        cases = [
            (quote(100_000, bid=199), "FADE"),
            (quote(100_000, width=2), "LIQUIDITY"),
            (quote(100_000, bs=39), "LIQUIDITY"),
            (quote(100_000, offers=39), "LIQUIDITY"),
            (quote(100_000, bs=40, offers=40), "CONFIRMED"),
        ]
        for row, expected in cases:
            self.assertEqual(plan([lagged(), row]).reason, expected)
        self.assertEqual(plan([quote(0, bs=39)]).reason, "DECISION")
        self.assertEqual(plan([quote(0)], stop=200).reason, "DECISION")

    def test_plan_types_and_units(self):
        for args in (dict(shares=True), dict(shares=0), dict(allowance=-1),
                     dict(stop=0), dict(latency_us=499_999), dict(first_only=1)):
            with self.assertRaises(ValueError):
                plan([quote(0)], **args)
        with self.assertRaises(ValueError):
            pressure([], False)
