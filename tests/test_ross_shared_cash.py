"""Shared-account P01 SIM reservations. Prices and cash are integer cents."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitReceipt, Plan, Selection, Snapshot,
)


class SharedCashTests(TestCase):
    def setUp(self):
        self.stocks = [CandidateIdentity("SIM" + str(i), con_id=i, currency="USD") for i in range(1, 6)]
        self.selection = Selection()
        self.selection.refresh(self.stocks)
        self.account = ActiveTrading(self.selection, 10000, lambda plan, *_: plan.size)

    def enter(self, stock, occurrence="first", size=30):
        self.account.start_trading(stock)
        plan = Plan(stock, occurrence, self.selection.sources(stock), 100, 120, 98, 95, 100, size)
        return self.account.confirm(plan, stock, 101, 99, True, "break")

    def test_five_simultaneous_triggers_share_one_cash_limit(self):
        gate = Barrier(5, timeout=5)

        def submit(stock):
            gate.wait()
            return self.enter(stock)

        with ThreadPoolExecutor(max_workers=5) as pool:
            grants = list(pool.map(submit, self.stocks))
        a = self.account
        self.assertEqual(sum(bool(k) for k in grants), 3)
        self.assertEqual(a.available, 1000)
        for stock, key in zip(self.stocks, grants):
            if not key:
                self.assertEqual(a.risk_reasons[(stock.key, "first")], ("ROSS_SIM_INSUFFICIENT_CASH",))
        winner = next(k for k in grants if k)
        stock = a.trades[winner].plan.stock
        flat = Snapshot(stock, 0, 0, 0, 95, {})
        self.assertFalse(a.entry_terminal(winner, flat, status="REJECTED", verified=False))
        self.assertEqual(a.available, 1000)
        self.assertTrue(a.entry_terminal(winner, flat, status="REJECTED", verified=True))
        self.assertEqual(a.available, 4000)
        loser = self.stocks[grants.index(None)]
        self.assertIsNone(self.enter(loser))
        self.assertIsNotNone(self.enter(loser, "new"))
        self.assertEqual(a.available, 1000)

    def test_stop_proceeds_wait_for_flat_and_keep_other_reservations(self):
        a = self.account
        x, y, z = self.stocks[:3]
        first, second = self.enter(x), self.enter(y)
        self.assertTrue(a.fill(first, x, "buy", 30, 99, 2))
        self.assertTrue(a.reconcile(first, x, 30, 0, 30, verified=True))
        self.assertEqual(a.available, 4028)
        self.assertTrue(a.stop_fill(first, x, "part", 10, 94, 1))
        self.assertEqual(a.available, 4027)
        self.assertTrue(a.stop_fill(first, x, "rest", 20, 93, 1))
        self.assertFalse(a.stop_fill(first, x, "rest", 20, 93, 1))
        self.assertEqual(a.available, 4026)
        self.assertIsNone(self.enter(z))
        self.assertEqual(a.risk_reasons[(z.key, "first")], ("ROSS_SIM_RECONCILIATION_REQUIRED",))
        snap = Snapshot(x, 0, 0, 0, 95, dict(a.trades[first].fills))
        self.assertFalse(a.settle_exit(first, ExitReceipt(first, 0, 1, snap, 0, 0, True, "FILLED", True)))
        self.assertEqual(a.available, 4026)
        self.assertFalse(a.settle_exit(first, ExitReceipt(first, 0, 2, snap, 0, 0, False, "FILLED", True)))
        self.assertTrue(a.trades[first].closed)
        self.assertEqual(a.available, 6826)
        self.assertEqual(a.trades[second].pending, 30)
        self.assertIsNotNone(self.enter(z, "next", 68))
        self.assertEqual(a.available, 26)

    def test_same_contract_and_partial_entry_do_not_double_reserve(self):
        a = self.account
        x = self.stocks[0]
        key = self.enter(x)
        self.assertIsNone(self.enter(x, "other"))
        self.assertEqual(a.risk_reasons[(x.key, "other")], ("ROSS_SIM_CONTRACT_BUSY",))
        self.assertEqual(a.available, 7000)
        self.assertTrue(a.fill(key, x, "entry", 10, 99, 2))
        self.assertEqual(a.available, 7008)
        partial = Snapshot(x, 10, 0, 10, 95, dict(a.trades[key].fills))
        self.assertFalse(a.entry_terminal(key, partial, status="CANCELLED", verified=False))
        self.assertEqual(a.available, 7008)
        self.assertTrue(a.entry_terminal(key, partial, status="CANCELLED", verified=True))
        self.assertEqual(a.available, 9008)

    def test_competing_retry_does_not_free_proceeds_twice(self):
        a = self.account
        x = self.stocks[0]
        k = self.enter(x)
        self.assertTrue(a.fill(k, x, "buy", 30, 99))
        self.assertTrue(a.reconcile(k, x, 30, 0, 30, verified=True))
        self.assertTrue(a.request_exit(k, "target"))

        def report(revision, status):
            t = a.trades[k]
            snap = Snapshot(x, t.owned, 0, 0, 95, dict(t.fills))
            return ExitReceipt(k, t.exit_attempt, revision, snap, 0, 0, False, status, True)

        self.assertEqual(a.settle_exit(k, report(1, "CLEAR")), 30)
        self.assertTrue(a.fill(k, x, "partial", -10, 110, 2))
        self.assertFalse(a.settle_exit(k, report(2, "REJECTED")))
        self.assertEqual(a.available, 7028)
        retry = report(3, "CLEAR")
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(lambda _: a.settle_exit(k, retry, retry=True), range(4))), 20)
        self.assertEqual(a.available, 7028)
        self.assertTrue(a.stop_fill(k, x, "stop", 20, 94, 1))
        self.assertEqual(a.available, 7027)
        done = report(4, "CANCELLED")
        self.assertFalse(a.settle_exit(k, done))
        self.assertFalse(a.settle_exit(k, done))
        self.assertTrue(a.trades[k].closed)
        self.assertEqual(a.available, 10007)

    def test_ambiguous_exit_keeps_partial_buy_reserved_and_accepts_late_fill(self):
        a = self.account
        x, y = self.stocks[:2]
        k, other = self.enter(x), self.enter(y)
        self.assertTrue(a.fill(k, x, "part", 10, 99))
        self.assertTrue(a.reconcile(k, x, 10, 20, 10, verified=True))
        self.assertTrue(a.request_exit(k, "manual"))
        t = a.trades[k]
        for rev, status, covered in ((1, "UNKNOWN", 0), (2, "CLEAR", 10)):
            # Snapshot claims cancellation but status or working stop disagrees.
            snap = Snapshot(x, 10, 0, covered, 95, dict(t.fills))
            update = ExitReceipt(k, 0, rev, snap, 0, 0, False, status, True)
            self.assertFalse(a.settle_exit(k, update))
            self.assertEqual((t.pending, t.covered, a.available), (20, 10, 4010))
            self.assertEqual(t.exit_revision, rev)
        self.assertTrue(a.fill(k, x, "late", 5, 98))
        self.assertEqual((t.owned, t.pending, a.available), (15, 15, 4020))
        good = Snapshot(x, 15, 0, 0, 95, dict(t.fills))
        self.assertFalse(a.settle_exit(k, ExitReceipt(k, 0, 1, good, 0, 0, False, "CLEAR", True)))
        self.assertEqual(a.settle_exit(k, ExitReceipt(k, 0, 3, good, 0, 0, False, "CLEAR", True)), 15)
        self.assertEqual((a.trades[other].pending, a.available), (30, 5520))
