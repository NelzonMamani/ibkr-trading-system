"""Synthetic, receipt-ordered examples for discretionary exit confirmation."""

import unittest

from research.ross_entry.continuation import Continuation, review_continuation
from research.ross_entry.selection import M


T = 100 * M


def tick(age, *, bid=205, size=200, offered=200):
    received = T + age
    return [received, received // M * M, 10, 3, bid, bid + 1, size, offered, True, False]


def tape(*depths):
    assert len(depths) == 5
    return [tick(i * M) for i in range(20)] + [
        tick(i * M, size=size) for i, size in enumerate(depths, 20)
    ]


def assess(rows, **overrides):
    inputs = dict(entry_us=T, as_of_us=T + 25 * M, paid=200, stop=195, shares=10)
    return review_continuation(rows, **{**inputs, **overrides})


class ContinuationTest(unittest.TestCase):
    def test_wait_for_all_five_complete_seconds(self):
        rows = tape(201, 201, 202, 150, 210)
        self.assertEqual(assess(rows, as_of_us=T + 25 * M - 1).reason, "TOO_EARLY")
        self.assertEqual(assess(rows), Continuation(True, "PERSISTENT_BID", 4))
        self.assertEqual(assess(rows, as_of_us=T + 29 * M), assess(rows))

    def test_last_observation_per_second_avoids_overweighting_a_burst(self):
        rows = tape(201, 180, 180, 180, 210)
        rows[21:21] = [tick(20 * M + j, size=500) for j in range(1, 31)]
        self.assertEqual(assess(rows), Continuation(False, "TRANSIENT_BID", 2))
        rows.insert(-1, tick(24 * M - 1, size=201))
        self.assertEqual(assess(rows), Continuation(True, "PERSISTENT_BID", 3))

    def test_final_advantage_is_mandatory(self):
        for final in (200, 199):
            self.assertEqual(
                assess(tape(220, 230, 250, 500, final)),
                Continuation(False, "FINAL_BID_WEAK", 4),
            )

    def test_final_ratio_equals_two(self):
        self.assertEqual(
            assess(tape(20, 20, 21, 200, 400)),
            Continuation(True, "STRONG_FINAL_BID", 1),
        )
        self.assertFalse(assess(tape(20, 20, 21, 200, 399)).hold)

    def test_price_and_size_requirements_override_vote(self):
        for field, bad in ((4, 204), (6, 9)):
            rows = tape(500, 501, 502, 503, 504)
            rows[21][field] = bad
            self.assertEqual(assess(rows).reason, "INSUFFICIENT_SUPPORT")
        self.assertTrue(assess(tape(10, 200, 220, 250, 270)).hold)

    def test_missing_bin_cannot_borrow_the_previous_book(self):
        rows = tape(500, 501, 502, 503, 504)
        del rows[22]
        self.assertEqual(assess(rows).reason, "INCOMPLETE_WINDOW")
        self.assertFalse(assess([]).hold)
        self.assertFalse(assess(rows[1:]).hold)

    def test_cutoff_excludes_even_a_new_receipt_with_an_old_source(self):
        rows = tape(500, 501, 502, 503, 504)
        after = tick(25 * M, bid=100, size=1)
        after[1] -= M
        self.assertEqual(assess(rows), assess(iter(rows + [after, None])))

    def test_subscription_changes_gaps_ties_and_reversed_clocks(self):
        rows = tape(500, 501, 502, 503, 504)
        for cut in (rows[:1] + rows[3:], rows[:10] + rows[9:]):
            self.assertEqual(assess(cut).reason, "BROKEN_SEQUENCE")
        for field, bad in ((2, 11), (3, 1), (1, T + 20 * M)):
            rows = tape(500, 501, 502, 503, 504)
            rows[22][field] = bad
            self.assertEqual(assess(rows).reason, "BROKEN_SEQUENCE")

    def test_invalid_books_fail_closed(self):
        for field, bad in (
            (1, T + 22 * M + 1), (1, T + 20 * M - 1), (6, 100.5),
            (7, 0), (8, 1), (8, False), (4, 206), (0, None),
        ):
            rows = tape(500, 501, 502, 503, 504)
            rows[22][field] = bad
            self.assertFalse(assess(rows).hold)
        self.assertFalse(assess([None]).hold)
        self.assertFalse(assess([[T]]).hold)

    def test_previous_stop_remains_binding(self):
        rows = tape(500, 501, 502, 503, 504)
        rows[15] = tick(15 * M, bid=195)
        self.assertEqual(assess(rows).reason, "STOP_TOUCHED")

    def test_bad_position_inputs(self):
        for overrides in (
            {"stop": 200}, {"entry_us": 0}, {"as_of_us": T - 1},
            {"shares": True}, {"paid": 200.0}, {"shares": 0}, {"stop": -1},
        ):
            with self.subTest(**overrides), self.assertRaises(ValueError):
                assess([], **overrides)


if __name__ == "__main__":
    unittest.main()
