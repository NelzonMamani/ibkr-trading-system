"""Synthetic cases only. No market files or broker interface."""

import unittest

from research.ross_entry.selection import M
from research.ross_entry.target_projection import TargetReview, review_target


T = 100 * M
BIDS = [204, 206, 207, 209, 217, 212, 210, 217, 223]


def tick(age, bid, width=1):
    at = T + age
    return [at, at, 1, 2, bid, bid + width, 200, 200, width > 0, False]


def tape(*later):
    return [tick(i * M, b) for i, b in enumerate(BIDS + list(later))]


def review(rows, **kwargs):
    terms = dict(entry_us=T, target_us=T + 8 * M, session_end_us=T + 90 * M,
                 paid=200, stop=190, target=220, shares=8)
    return review_target(rows, **{**terms, **kwargs})


class ProjectionTests(unittest.TestCase):
    def test_prefix_sets_projection_and_future_only_changes_trigger(self):
        self.assertEqual(review(tape()), TargetReview("END", 239))
        self.assertEqual(review(tape(239)), TargetReview("FORECAST", 239, T + 9 * M))
        self.assertEqual(review(tape(195)), TargetReview("FLOOR", 239, T + 9 * M))

    def test_no_consumption_after_first_trigger(self):
        def records():
            yield from tape(228, 241)
            raise AssertionError("read past trigger")
        self.assertEqual(review(records()), TargetReview("FORECAST", 239, T + 10 * M))

    def test_twice_risk_cap_and_odd_median_difference(self):
        self.assertEqual(review(tape(), stop=194).projection, 235)
        q = tape()
        q[1] = tick(M, 205)
        self.assertEqual(review(q).projection, 240)

    def test_requires_fresh_recovery_and_pullback(self):
        for i, bid in [(7, 210), (4, 212), (6, 204), (4, 223)]:
            q = tape()
            q[i] = tick(i * M, bid)
            self.assertIsNone(review(q).projection)
        q = tape()
        del q[3]
        q[2][0] -= 1
        q[2][1] -= 1
        self.assertIsNone(review(q).projection)

    def test_offer_wall_depth_and_spread(self):
        q = tape()
        for row in q[:3]:
            row[7] = 2_000
        self.assertEqual(review(q).projection, 239)
        q[3][7] = 2_000
        self.assertIsNone(review(q).projection)
        for field, value in [(5, 227), (6, 79), (7, 79)]:
            q = tape()
            q[8][field] = value
            self.assertEqual(review(q).reason, "WEAK_BOOK")

    def test_cost_threshold_and_floor(self):
        self.assertEqual(review(tape(), extra=14).reason, "COST")
        self.assertEqual(review(tape(211), extra=8).reason, "FLOOR")
        self.assertEqual(review(tape(211)).reason, "END")

    def test_order_and_continuity(self):
        for field, bad in [(0, T + M), (1, T), (1, T + 3 * M), (2, 2),
                           (3, 3), (4, 212), (6, 0), (7, False), (8, False)]:
            q = tape()
            q[2][field] = bad
            self.assertEqual(review(q).reason, "INVALID_BOOK")
        self.assertEqual(review(tape()[1:]).reason, "MISSING_BOOK")
        self.assertEqual(review(tape()[:-1]).reason, "MISSING_BOOK")
        q = tape()
        q[4] = tick(4 * M, 190)
        self.assertEqual(review(q).reason, "STOP_TOUCHED")

    def test_reversal_needs_six_uninterrupted_seconds(self):
        self.assertEqual(review(tape(230, *[220] * 6)).reason, "END")
        self.assertEqual(review(tape(230, *[220] * 7)),
                         TargetReview("REVERSAL", 239, T + 16 * M))
        self.assertEqual(review(tape(230, *[220] * 6, 221, 220)).reason, "END")

    def test_lock_remembers_stop_and_cannot_price_an_exit(self):
        q = tape() + [tick(9 * M, 190, 0)]
        self.assertEqual(review(q), TargetReview("END", 239))
        self.assertEqual(review(q + [tick(9 * M + 10_000, 245)]).reason, "STOP")
        self.assertEqual(review(q + [tick(9 * M + 10_001, 245)]).reason, "GAP")
        self.assertEqual(review(q + [tick(9 * M + 10_001, 215, 0)]).reason, "LOCK")

    def test_protective_priorities_at_deadline(self):
        for bid, size, why in [(240, 200, "TIME"), (240, 7, "SIZE"),
                               (210, 7, "FLOOR"), (189, 7, "STOP")]:
            q = tape(*[223] * 29, bid)
            q[-1][6] = size
            self.assertEqual(review(q), TargetReview(why, 239, T + 38 * M))

    def test_original_hard_deadline(self):
        q = [tick(i * M, 204) for i in range(-32, 0)] + tape(*[223] * 20)
        self.assertEqual(review(q, entry_us=T - 32 * M),
                         TargetReview("TIME", 239, T + 28 * M))

    def test_broken_extension_is_unresolved(self):
        q = tape(240)
        self.assertEqual(review(q, session_end_us=T + 9 * M), TargetReview("GAP", 239))
        q[-1][3] = 33
        self.assertEqual(review(q), TargetReview("GAP", 239))
        self.assertEqual(review(tape() + [tick(11 * M, 240)]), TargetReview("GAP", 239))

    def test_invalid_terms(self):
        for args in [dict(extra=-1), dict(shares=True), dict(target=200),
                     dict(stop=200), dict(entry_us=0), dict(session_end_us=T)]:
            with self.assertRaises(ValueError):
                review(tape(), **args)
