"""Synthetic tests of a downside estimate on sampled bid prefixes."""

import unittest
from collections import deque

from research.ross_entry.bid_floor import estimate_bid_floor


class BidFloorTest(unittest.TestCase):
    def test_missing_history(self):
        for n in range(5):
            self.assertIsNone(estimate_bid_floor([100] * n, 1))

    def test_rising_bids_do_not_subsidize_the_spread(self):
        self.assertEqual(estimate_bid_floor([105, 110, 115, 120, 125], 3), 123)

    def test_charges_worst_two_step_decline_once(self):
        # The declines are 7, 3 and -2. A 1-cent spread gives a 4-cent allowance.
        self.assertEqual(estimate_bid_floor((112, 108, 105, 105, 107), 1), 103)

    def test_odd_allowance_rounds_up(self):
        self.assertEqual(estimate_bid_floor((112, 108, 105, 105, 107), 2), 102)

    def test_ignores_expired_drop(self):
        self.assertEqual(estimate_bid_floor([240] + [100] * 13, 2), 99)
        self.assertEqual(estimate_bid_floor([240] + [100] * 12, 2), 29)

    def test_rolling_window_supports_a_deque(self):
        self.assertEqual(estimate_bid_floor(deque([112, 108, 105, 105, 107]), 1), 103)

    def test_nonpositive_output_abstains(self):
        self.assertIsNone(estimate_bid_floor([1] * 5, 2))
        self.assertIsNone(estimate_bid_floor([100, 90, 10, 8, 4], 1))

    def test_immutable_prefix(self):
        bids = [100, 100, 100, 100, 100]
        result = estimate_bid_floor(bids, 2)
        self.assertEqual(bids, [100] * 5)
        self.assertEqual(result, 99)
        self.assertEqual(estimate_bid_floor((bids + [10])[:5], 2), result)

    def test_rejects_invalid_prices_and_spreads(self):
        for value in (True, False, 0, -1, 1.5, "1", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    estimate_bid_floor([100] * 4 + [value], 2)
                with self.assertRaises(ValueError):
                    estimate_bid_floor([100] * 5, value)

    def test_rejects_malformed_sequences(self):
        for bids in ("10001", b"10001", bytearray(b"10001"), None, 100, {1, 2}):
            with self.assertRaises(ValueError):
                estimate_bid_floor(bids, 1)


if __name__ == "__main__":
    unittest.main()
