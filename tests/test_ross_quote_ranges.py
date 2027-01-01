"""Synthetic price-range, cutoff and observation checks."""
import unittest
from dataclasses import replace
from datetime import date

from research.ross_entry.quote_ranges import Band, Context, Outcome, Ranges, context, observe
from research.ross_entry.selection import M

NOW = 86400 * M
CUT = date(1970, 1, 2)


def quote(t, bid=200):
    return [t, t, 1, 2, bid, bid + 1, 50, 50, True, 0]


def tape():
    return [quote(NOW + i * M // 2) for i in range(-20, 23)]


def samples(n=30):
    records = []
    for i in range(n):
        x = Context((i + 1) * 20 * M, 200, 201, 0, 0)
        records.append((i % 3, x, Outcome(x.at + 11 * M, 0, -i, i)))
    return records


class RangeTest(unittest.TestCase):
    def test_context_is_a_prefix(self):
        q = tape()
        q[0][4] = 197
        self.assertEqual(context(q[:21], NOW), context(q, NOW))
        self.assertEqual(context(q, NOW), Context(NOW, 200, 201, 3, 3))
        self.assertIsNone(context(q[:19], NOW))
        q[10][2] += 1
        self.assertIsNone(context(q, NOW))

    def test_horizons_are_delayed_on_both_clocks(self):
        q = tape()
        x = context(q, NOW)
        q[21][1] -= 1
        q[22][5] += 2
        q[24] = quote(q[24][0], 170)
        q[25] = quote(q[25][0], 195)
        self.assertIsNone(observe(q, x))
        q.append(quote(NOW + 11500000, 208))
        self.assertEqual(observe(q, x), Outcome(NOW + 11500000, 2, -5, 8))

    def test_future_chain_breaks_invalidate_label_only(self):
        for i, value in ((1, NOW), (2, 12), (3, 3), (4, 201), (6, 0), (8, False)):
            q = tape()
            x = context(q, NOW)
            q[25][i] = value
            self.assertEqual(x, context(q, NOW))
            self.assertIsNone(observe(q, x))
        q = tape()
        q.insert(25, q[25])
        self.assertIsNone(observe(q, context(q, NOW)))

    def test_training_is_frozen_and_sufficiently_diverse(self):
        x = context(tape(), NOW)
        prior = samples()
        later = [(i, replace(x, at=NOW + i * 20 * M),
                  Outcome(NOW + (20 * i + 11) * M, 10, -60, 60)) for i in range(60)]
        model = Ranges(CUT, later + prior)
        self.assertEqual(model.estimate(x), Band(30, 3, 201, 173, 222))
        self.assertIsNone(model.estimate(replace(x, span=2)))
        self.assertEqual(model.estimate(replace(x, span=2), pooled=True), model.estimate(x))
        with self.assertRaises(ValueError):
            model.estimate(prior[0][1])
        self.assertIsNone(Ranges(CUT, prior[:29]).estimate(x))
        self.assertIsNone(Ranges(CUT, [(1, a, b) for _, a, b in prior]).estimate(x))

    def test_thinning_does_not_select_on_the_label(self):
        x = context(tape(), NOW)
        records = samples()
        too_close = (0, replace(records[0][1], at=15 * M), None)
        self.assertIsNone(Ranges(CUT, records + [too_close]).estimate(x))
        across_midnight = (0, replace(x, at=NOW - 10 * M), Outcome(NOW + M, 0, 0, 0))
        self.assertIsNone(Ranges(CUT, records[:29] + [across_midnight]).estimate(x))
        with self.assertRaises(ValueError):
            Ranges(CUT, [(0, records[0][1], Outcome(23 * M, 0, -1, 1))])

    def test_scenario_charges_both_sides(self):
        b = Band(40, 4, 200, 197, 210)
        self.assertEqual(b.net_at_high(1), 800 - 201 - 209)
        self.assertEqual(b.net_at_high(1, 2), 400 - 203 - 207)
        with self.assertRaises(ValueError):
            b.net_at_high(True)
        with self.assertRaises(ValueError):
            b.net_at_high(1, -1)
