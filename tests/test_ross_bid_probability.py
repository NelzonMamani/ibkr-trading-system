"""Synthetic offline tests for decision-time bid forecasts."""

import unittest
from dataclasses import replace
from datetime import date
from importlib.util import find_spec

from research.ross_entry.bid_probability import BidRisk, Label, label, signal
from research.ross_entry.selection import M

T = 10 * M
DAY = 86_400 * M
CUTOFF = date(1970, 1, 2)


def quote(t, bid=100, *, lag=0, stream=1):
    return [t, t - lag, stream, 1, bid, bid + 2, 30, 10, True, False]


def tape():
    return [quote(t) for t in range(T - 6 * M, T + 1, M // 4)]


class BidSampleTests(unittest.TestCase):
    def test_prefix_only_and_feature_scale(self):
        rows = tape()
        x = signal(rows, T)
        self.assertEqual(x, signal(rows + [quote(T + 1, 5)], T))
        self.assertEqual(x.bid, 100)
        self.assertEqual(x.values[:4], (2, 0, 0, 0))
        self.assertEqual(x.values[5:9], (.5, .5, .5, .5))
        self.assertFalse(any(x.values[9:]))
        with self.assertRaises(ValueError):
            replace(x, values=(float("nan"),) * 16)

    def test_missing_stale_ambiguous_and_reversed(self):
        rows = tape()
        for sample in ([], rows[-3:], rows[:-3], rows + rows[-1:],
                       rows[:-1] + [quote(T, stream=2)],
                       rows[:-1] + [quote(T, lag=M)]):
            self.assertIsNone(signal(sample, T))

    def test_both_clocks_must_clear_delay_and_flat_is_not_down(self):
        rows = tape()
        x = signal(rows, T)
        at = T + M // 2
        self.assertEqual(label(rows + [quote(at, 99)], x), Label(at, at, True))
        later = rows + [quote(at, 99, lag=1), quote(at + 5, lag=5)]
        self.assertEqual(label(later, x), Label(at, at + 5, False))
        self.assertIsNone(label(later[:-1], x))

    def test_discontinuities_and_ties_abstain(self):
        rows = tape()
        x = signal(rows, T)
        at = T + M // 2
        locked = quote(T + 1)
        locked[5] = locked[4]
        for tail in ([], [locked, quote(at)], [quote(at, stream=2)],
                     [quote(at)] * 2, [quote(T + 2 * M + 1)]):
            self.assertIsNone(label(rows + tail, x))


class PriorDayTests(unittest.TestCase):
    def test_embargo_includes_result_arrival(self):
        x = signal(tape(), T)
        later = replace(x, at=DAY)
        risk = BidRisk(CUTOFF, [
            (x, None), (x, Label(T + M, T + M, True)),
            (replace(x, at=DAY - M), Label(DAY - 1, DAY, True)),
            (later, Label(DAY + M, DAY + M, False)),
        ])
        self.assertEqual(risk.count, 1)
        self.assertIsNone(risk.estimate(later))
        with self.assertRaises(ValueError):
            risk.estimate(x)
        with self.assertRaises(ValueError):
            BidRisk(CUTOFF, [(x, Label(T + 1, T + M, True))])

    @unittest.skipUnless(find_spec("sklearn"), "optional estimator dependency")
    def test_batch_predicts_decline_class(self):
        from threadpoolctl import threadpool_limits
        from sklearn.ensemble import HistGradientBoostingClassifier  # noqa: F401

        rows = tape()
        a = signal(rows, T)
        rows[-1][5] += 2
        b = signal(rows, T)
        records = []
        for i in range(500):
            at = T + i * 3 * M
            down = bool(i % 2)
            records.append((replace(b if down else a, at=at), Label(at + M, at + M, down)))
        test = [replace(x, at=DAY) for x in (a, b)]
        with threadpool_limits(limits=1):
            risk = BidRisk(CUTOFF, records)
            low, high = risk.batch(test)
            self.assertLess(low, .5)
            self.assertGreater(high, .5)
            self.assertEqual(high, risk.estimate(test[1]))
