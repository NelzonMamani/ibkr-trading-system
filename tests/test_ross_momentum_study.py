"""Synthetic bar paths and time-ordered selection checks."""
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from research.ross_entry.momentum_study import (
    Bar, Rule, Study, candidates, choose, observations, plan, simulate,
)
from research.ross_entry.study_cli import evaluate, metrics, read_sample


DAY = date(2025, 1, 6)


def series(day=DAY):
    prices = [200, 200, 200, 201, 310, 205, 212, 215, 223, 250]
    bars = [Bar(day, "DEMO", i, p, p + 1, p - 1, p, 10000)
            for i, p in enumerate(prices)]
    bars[3] = replace(bars[3], close=205, high=205, volume=30000)
    return bars


class MomentumTest(unittest.TestCase):
    def setUp(self):
        self.path = series()
        self.tape = {b.slot: b for b in self.path}
        self.alert = next(observations(self.path, 1))
        self.terms = plan(self.alert, 200000, 0)

    def trade(self):
        return simulate(self.alert, self.tape, self.terms, "time", 0)

    def test_prefix_only(self):
        self.assertEqual(self.alert, next(observations(self.path[:4], 1)))
        self.assertTrue(self.alert.volume_surge)
        self.assertEqual(self.alert.setups, {"open", "break", "pullback", "reclaim"})
        self.assertIsNone(self.alert.relative)
        self.assertFalse(Rule("any", "activity").accepts(self.alert))
        self.assertTrue(Rule("range", "agreement", .85).accepts(self.alert))

    def test_zero_median_is_not_surge(self):
        for i in (0, 1):
            self.path[i] = replace(self.path[i], volume=0)
        self.assertFalse(next(observations(self.path, 1)).volume_surge)

    def test_delayed_open_and_adverse_prices(self):
        t = self.trade()
        self.assertEqual((t.entry_slot, t.paid, t.exit_slot, t.sold), (5, 206, 9, 249))
        self.assertGreater(t.net, 0)
        self.assertLessEqual(t.reserve, 18500)
        self.assertIsNone(plan(self.alert, 10, 0))

    def test_gap_counts_loss(self):
        self.tape[5] = Bar(DAY, "DEMO", 5, 180, 181, 179, 180, 2000)
        self.tape[6] = replace(self.tape[5], slot=6)
        t = self.trade()
        self.assertEqual((t.reason, t.paid, t.sold, t.exit_slot), ("gap", 181, 179, 6))
        self.assertLess(t.net, 0)

    def test_stop_and_fade_use_delayed_open(self):
        self.tape[5] = replace(self.tape[5], low=196, close=198)
        self.assertEqual((self.trade().exit_slot, self.trade().reason), (7, "stop"))
        self.tape[5] = replace(self.tape[5], close=204)
        t = simulate(self.alert, self.tape, self.terms, "fade", 0)
        self.assertEqual((t.exit_slot, t.reason), (7, "fade"))

    def test_missing_sale_halts_wallet(self):
        self.path[9] = replace(self.path[9], volume=0)
        s = Study(self.path, 15, {DAY: 26})
        r = s.run(Rule(), [DAY])
        self.assertEqual(metrics(r)["pending"], 1)
        self.assertIsNone(metrics(r)["win_pct"])
        self.assertIsNone(r.net)
        self.tape[9] = self.path[9]
        self.tape[11] = replace(self.path[8], slot=11)
        self.assertEqual(self.trade().exit_slot, 11)
        self.tape.pop(5)
        self.assertIsNone(self.trade())

    def test_session_and_rule_validation(self):
        with self.assertRaises(ValueError):
            Study(self.path + [self.path[1]], 15, {DAY: 26})
        with self.assertRaises(ValueError):
            Study(self.path, 15, {DAY: 9})
        with self.assertRaises(ValueError):
            Rule(exit_name="future")
        self.assertFalse(list(observations(self.path[1:], 1)))
        self.assertEqual(len(set(candidates())), 504)

    def test_selection_consumes_one_shot_dates_once(self):
        days = [DAY + timedelta(days=i) for i in range(4)]
        rows = [b for d in days for b in series(d)]
        study = Study(rows, 5, dict.fromkeys(days, 78))
        r, trials = choose(study, iter(days[:3]), minimum=3, rules=[Rule(), Rule("open")])
        self.assertIsNone(r)  # Neither improves on the other.
        self.assertEqual([len(x.tickets) for t in trials for x in t[1:]], [3]*4)
        self.assertEqual(study.alerts[-1].relative, 1)

    def test_csv_boundary_and_exclusive_ledger(self):
        header = "day,symbol,slot,opening,high,low,close,volume,session_slots\n"
        row = "2025-01-06,DEMO,0,200,201,199,200,500,"
        with self.assertRaises(ValueError):
            read_sample(StringIO(header + row + "26\n" + row + "28\n"), 15)
        data = header + row + "26\n" + row.replace("01-06", "01-07") + "26\n"
        s = read_sample(StringIO(data), 15)
        with self.assertRaises(ValueError):
            evaluate(s, DAY)
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "ledger.jsonl"
            split = DAY + timedelta(days=1)
            output = evaluate(s, split, p)
            self.assertIsNone(output["selected"])
            self.assertEqual(len(p.read_text().splitlines()), 504)
            with self.assertRaises(FileExistsError):
                evaluate(s, split, p)


class ForecastTest(unittest.TestCase):
    def test_as_traded_cutoff(self):
        header = "day,symbol,slot,opening,high,low,close,volume,session_slots,valid_from\n"
        row = "2025-01-06,DEMO,0,200,201,199,200,500,26,2025-01-07\n"
        rows = row + row.replace("01-06", "01-07")
        sample = read_sample(StringIO(header + rows), 15)
        self.assertEqual(list(sample.slots), [DAY + timedelta(days=1)])
        with self.assertRaises(ValueError):
            read_sample(StringIO(header + rows.replace("07,DEMO", "08,DEMO")
                                .replace("26,2025-01-07", "26,2025-01-08", 1)), 15)

    def test_future_cannot_change_forecast(self):
        from research.ross_entry.forecast import PositiveForecast, fit
        days = [DAY + timedelta(days=j) for j in range(14)]
        boundary = days[-1]
        past = [b for d in days[:-1] for b in series(d)]
        q = Study(past + series(boundary), 5, dict.fromkeys(days, 78))
        standard = fit(q, boundary)
        self.assertEqual(standard, fit(Study(past, 5, q.slots), boundary))
        with self.assertRaises(ValueError):
            standard.estimate(q.alerts[0])
        with self.assertRaises(ValueError):
            PositiveForecast(standard, standard)
        f = PositiveForecast(standard, fit(q, boundary, 2))
        self.assertTrue(f.accepts(q.alerts[-1]))
        self.assertEqual(q.run(f, [boundary]).wins, 1)

    def test_session_limit_and_unresolved_outcomes(self):
        from research.ross_entry.forecast import History, features
        a = next(observations(series(), 1))
        rows = tuple(((DAY - timedelta(days=j), "DEMO"), features(a), 25)
                     for j in range(1, 13))
        self.assertIsNone(History(DAY, 0, rows[:4]*5).estimate(a).mean_net_usd)
        self.assertEqual(History(DAY, 0, rows).estimate(a).win_fraction, 1)
        broken = rows[1:] + ((rows[0][0], features(a), None),)
        self.assertIsNone(History(DAY, 0, broken).estimate(a).mean_net_usd)
