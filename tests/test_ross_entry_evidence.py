"""Synthetic receipt streams. No external data, credentials or connections."""

import csv
import gzip
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from research.ross_entry.__main__ import replay
from research.ross_entry.costs import Mark, adverse, breakeven, budget, net100, offer
from research.ross_entry.patterns import recent, renewed_depth, room
from research.ross_entry.recovery import WatchRecovery
from research.ross_entry.replay import paired, scan
from research.ross_entry.selection import Event, M, Selection, persistence, state_at
from research.ross_entry.support import entry_support

SEG = "a" * 64
T = 40 * M
EVENT = Event(SEG, "SYN", 10, T, True, True, True)


def book(t, b=340, a=341, bs=400, az=100, stream=1):
    return [t, t // M * M, stream, 3, b, a, bs, az, True, False]


def data():
    quotes = [book(T - 900000, 305, 306), book(T - 400000, 340, 346, 200, 500), book(T)]
    bars = [
        [t, t + 1000, v, 20, p, p + 2, p - 2]
        for t, p, v in zip(
            range(14 * M, 40 * M, 5 * M),
            (320, 330, 345, 360, 335, 350),
            (20000, 20000, 20000, 30000, 20000, 10000),
        )
    ]
    bars[-1][6] = 334
    return quotes, bars


def run(q, b, events=(EVENT,), phase="RTH"):
    return list(
        scan(Selection(events), SEG, "SYN", 10, phase, 10 * M, 42 * M, q, b, [])
    )


class Evidence(unittest.TestCase):
    def test_spanning_bid_counts_only_inside_window(self):
        now = T + 100000
        boundary = now - 30 * M
        low = book(boundary - 200000, 305, 306)
        tail = [book(t) for t in range(boundary + 300000, now, 400000)]
        self.assertEqual(persistence([low, *tail], now, tight=True)[:2], (35, 30 * M))
        # One microsecond short, despite a long pre-window hold.
        short = [low, book(boundary + 99999), *tail]
        self.assertEqual(persistence(short, now)[0], 0)
        self.assertEqual(persistence([low, book(boundary + 100000), *tail], now)[0], 35)
        self.assertEqual(persistence([low, book(boundary), *tail], now)[0], 0)

    def test_spanning_bid_requires_continuity(self):
        now = T + 100000
        low = book(9900000, 305, 306)
        tail = [book(t) for t in range(10400000, now, 400000)]
        for prior in ([low, low], [book(9900000, 305, 306, stream=2)],
                      [book(9200000, 305, 306)], [low[:8] + [False, False]]):
            self.assertEqual(persistence(prior + tail, now)[0], 0)
        self.assertEqual(persistence([book(9899999, 305, 306), *tail], now, tight=True)[0], 0)

    def test_prefix_equivalence(self):
        q, b = data()
        (one,) = paired(run(q, b))
        self.assertEqual(
            (one.at, one.rule, one.rise, one.allowance),
            (T + 100000, "covered_offer", 35, 4),
        )
        self.assertLessEqual(one.shares, 5)
        self.assertLessEqual(one.reserve_cents, 18500)
        later = run(
            q + [book(T + 100001, 300, 301)], b + [[T, T + 100001, 1, 20, 50, 60, 10]]
        )
        self.assertEqual(one, later[0])
        self.assertEqual([], run(q, b, phase="CLOSED"))
        self.assertEqual([], run(q, b, phase="ON_PROBE"))

    def test_selection_changes(self):
        q, b = data()
        for change in (
            {"contract": 11},
            {"scanner": False},
            {"quote": False},
            {"selected": False},
        ):
            self.assertFalse(run(q, b, [EVENT, replace(EVENT, at=T + 50000, **change)]))
        self.assertFalse(run(q, b, [EVENT, EVENT]))
        self.assertFalse(run(q, b, [replace(EVENT, at=T - 2 * M)]))

    def test_duplicates_gaps_and_future_bars(self):
        q, b = data()
        self.assertFalse(run(q + q[-1:], b))
        self.assertFalse(run(q[:-1] + [book(T, stream=2)], b))
        b[-1][1] = T + 150000
        self.assertFalse(run(q, b))
        with self.assertRaises(ValueError):
            run(q[::-1], b)

    def test_history_and_expiry(self):
        q, b = data()
        q[0] = book(T - 950000, 305, 306)
        self.assertEqual(persistence(q, T + 100000)[0], 35)
        self.assertEqual(persistence(q, T + 100000, tight=True)[0], 0)
        self.assertFalse(state_at(q, 2, T + 500001))
        q[0][8] = False
        self.assertEqual(persistence(q, T + 100000)[0], 0)
        self.assertFalse(list(paired(run(q, b))))

    def test_batched_prints(self):
        p = [T - 200000, T - 200001, 1, 341, 5, 10, True, True]
        x = [T, T - 1000, 1, 341, 6, 16, True, True]
        self.assertEqual(recent(T, book(T), [p, x]), 6)
        x[5] += 1
        self.assertEqual(recent(T, book(T), [p, x]), 0)

    def test_depth(self):
        anchor = {
            "t": T - 4 * M,
            "details": {
                "bar_received": T - 5 * M,
                "ask": 341,
                "bid": 340,
                "higher_low": 335,
            },
        }
        bars = [
            [T - 5 * M, T - 5 * M, 900, 3, 339, 342, 335],
            [T, T, 700, 3, 340, 341, 337],
        ]
        self.assertTrue(renewed_depth(T, anchor, book(T, bs=1300, az=1200), bars))
        self.assertFalse(renewed_depth(T, anchor, book(T), bars))
        bars[1][1] += 1
        self.assertFalse(renewed_depth(T, anchor, book(T, bs=1300, az=1200), bars))

    def test_budget(self):
        m = Mark(340, 341, 400, 100, 330, T)
        for pad in range(1, 5):
            n, limit, stop, _, reserve = offer(m, 200000, pad, 2)
            rise = breakeven(m, pad)
            self.assertLessEqual(n, 5)
            self.assertLessEqual(reserve, 18500)
            for delta in (-1, 0):
                bid = m.bid + rise + delta
                self.assertEqual(
                    net100(n, limit + adverse(limit, 2),
                           max(1, bid - adverse(bid, 2))) > 0, delta == 0
                )
            self.assertEqual(budget(m, rise, pad), pad)
            self.assertGreaterEqual(net100(n, limit + 3, stop - 3), -20000)
        self.assertIsNone(offer(m, 1, 1, 2))
        for pad in (True, 0, 5):
            with self.assertRaises(ValueError):
                offer(m, 200000, pad, 2)
        self.assertIsNone(room(m, [])[1])

    def test_cooldown(self):
        q, b = data()
        (o,) = run(q, b)
        self.assertEqual(list(paired([o, o, replace(o, at=o.at + 59 * M)])), [o])
        self.assertFalse(list(paired([replace(o, rule="retest")])))

    def test_stream_boundaries(self):
        s = WatchRecovery(SEG, 1, "SYN", 10, T, T + M, phase="RTH")
        s.on_selection(EVENT)
        s.on_quote(book(T))
        self.assertIsNone(s.at(T))
        with self.assertRaises(ValueError):
            s.on_quote(book(T))
        with self.assertRaises(ValueError):
            s.on_selection(replace(EVENT, symbol="X"))

    def test_first_supported_quote(self):
        q, b = data()
        (item,) = paired(run(q, b))
        before = book(T + 700000)
        eligible = book(T + M)
        self.assertEqual(entry_support(item, q + [before]), ("END", None))
        self.assertEqual(
            entry_support(item, q + [before, eligible]), ("SUPPORTED", T + M)
        )
        high = book(T + M, 342, 343)
        self.assertEqual(
            entry_support(item, q + [high, book(T + M + 1)])[0], "ABOVE_CAP"
        )
        self.assertEqual(entry_support(item, q + [eligible, eligible])[0], "AMBIGUOUS")
        self.assertEqual(entry_support(item, q + [book(T + M, az=1)])[0], "SIZE")
        self.assertEqual(entry_support(item, q + [book(T + M, stream=4)])[0], "BROKEN")
        self.assertEqual(entry_support(item, q + [book(T + 4 * M)])[0], "TIMEOUT")
        self.assertEqual(
            entry_support(item, q + [book(T + 200000, 300, 301)])[0], "STOP"
        )

    def test_selection_expiry_and_latest_contract(self):
        index = Selection([EVENT, replace(EVENT, at=T + 2 * M + 1, contract=11)])
        self.assertEqual(index.state(SEG, "SYN", 10, T + 2 * M), "QUALIFIED")
        self.assertEqual(index.state(SEG, "SYN", 10, T + 2 * M + 1), "REPLACED")
        self.assertEqual(index.state(SEG, "SYN", 11, T + 4 * M + 2), "NO_RECENT")

    def test_local_replay(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "replay").mkdir()
            meta = {
                "start": "1970-01-01T00:00:10Z",
                "end": "1970-01-01T00:00:42Z",
                "phase": "RTH",
            }
            (root / "inventory.json").write_text(json.dumps({"segments": {SEG: meta}}))
            q, b = data()
            (root / "replay" / (SEG + ".gz")).write_bytes(
                gzip.compress(json.dumps([[1, "SYN", 10], q, b, []]).encode())
            )
            path = root / "events.csv.gz"
            with gzip.open(path, "wt", newline="") as f:
                w = csv.writer(f)
                w.writerow(
                    [
                        "segment",
                        "symbol",
                        "con_id",
                        "frozen_utc",
                        "pillar_match",
                        "scanner_fresh",
                        "quote_valid",
                    ]
                )
                w.writerow([SEG, "SYN", 10, "1970-01-01T00:00:40Z", True, True, True])
            result = replay(root, path)
            self.assertFalse(result["execution_allowed"])
            self.assertEqual(sum(x["paired"] for x in result["observations"]), 1)


if __name__ == "__main__":
    unittest.main()
