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

    def test_unbound_exit_batch_can_be_corrected_at_same_clock(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from src.strategies.ross_momentum.three_engine_replay import (
            ExitFill, RossSimFrame, RossSimSession,
        )

        a = self.account
        x, y = self.stocks[:2]
        k, other = self.enter(x), self.enter(y)
        for key, stock in ((k, x), (other, y)):
            self.assertTrue(a.fill(key, stock, stock.symbol, 30, 99))
            self.assertTrue(a.reconcile(key, stock, 30, 0, 30, verified=True))
        session = RossSimSession(cash=10000, history=lambda *_: None, entry_guard=None,
                                 risk=SimpleNamespace(assess_simulated_trade_intent=lambda *_: None))
        session.account = a
        a.entry_asks = {}
        a.recovery_only = True
        stop = ExitFill(other, y, "stop", 30, 94, 0)
        clear = ExitReceipt(k, 0, 1, Snapshot(x, 30, 0, 0, 95, {x.symbol: (30, 99, 0)}),
                            0, 0, False, "CLEAR", True)
        stale = ExitReceipt(("missing",), 0, 1, clear.snapshot, 0, 0, False, "CLEAR", True)

        def frame(receipts):
            return RossSimFrame(102, (), None, {}, {}, exit_requests={k: "manual"},
                                exit_fills=(stop,), exit_receipts=receipts)

        valid = frame((clear,))
        for invalid in (frame((clear, stale)),
                        replace(valid, exit_requests={k: "manual", stale.key: "manual"}),
                        replace(valid, exit_fills=(stop, replace(stop, key=stale.key)))):
            with self.assertRaises(ValueError):
                session.advance(invalid)
            self.assertEqual((session.now, session.exit_quantities, a.trades[k].exit_phase), (0, {}, ""))
            self.assertEqual(a.trades[other].owned, 30)
        self.assertFalse(session.advance(valid))
        self.assertEqual(session.exit_quantities, {k: 30})
        self.assertEqual(a.trades[other].owned, 0)
        self.assertFalse(session.advance(replace(valid, now=103)))
        self.assertEqual(session.exit_quantities, {})
        self.assertEqual(a.trades[other].exit_phase, "DRAIN")

    def test_conflicting_stop_or_late_fill_fences_rejected_sell_retry(self):
        from src.strategies.ross_momentum.three_engine_replay import ExitFill
        from dataclasses import replace

        for stock, race in zip(self.stocks, ("stop", "replace", "fill", "snapshot")):
            with self.subTest(race=race):
                a = self.account
                key = self.enter(stock, size=3)
                self.assertTrue(a.fill(key, stock, stock.symbol, 3, 99))
                self.assertTrue(a.reconcile(key, stock, 3, 0, 3, verified=True))
                self.assertTrue(a.request_exit(key, "manual"))
                t = a.trades[key]

                def receipt(revision, status):
                    snap = Snapshot(stock, t.owned, 0, 0, 95, dict(t.fills))
                    return ExitReceipt(key, t.exit_attempt, revision, snap, 0, 0, False, status, True)

                self.assertEqual(a.settle_exit(key, receipt(1, "CLEAR")), 3)
                rejected = receipt(2, "REJECTED")
                self.assertEqual(a.settle_exit(key, rejected), 0)
                if race == "fill":
                    self.assertTrue(a.apply_exit_fill(ExitFill(key, stock, "late", 1, 97, 1)))
                else:
                    conflict = replace(rejected, working_stop=3 if race == "stop" else 0,
                                       replace_pending=race == "replace")
                    if race == "snapshot":
                        conflict = replace(rejected, snapshot=replace(rejected.snapshot, covered=3))
                    self.assertEqual(a.settle_exit(key, conflict), 0)
                self.assertEqual(a.settle_exit(key, receipt(3, "CLEAR"), retry=True), 0)
                self.assertEqual(a.settle_exit(key, receipt(4, "CANCELLED")), 0)
                retry = receipt(5, "CLEAR")
                self.assertEqual(a.settle_exit(key, retry, retry=True), 2 if race == "fill" else 3)
                self.assertEqual(a.settle_exit(key, retry, retry=True), 0)
                self.assertTrue(a.apply_exit_fill(ExitFill(key, stock, "final"+stock.symbol, t.owned, 97, 2)))
                self.assertEqual(a.settle_exit(key, receipt(6, "FILLED")), 0)
                self.assertTrue(t.closed)

    def test_partial_buy_requires_typed_execution_evidence_before_cash_release(self):
        a = self.account
        x = self.stocks[0]
        k = self.enter(x)
        self.assertTrue(a.fill(k, x, "buy", 1, 99))
        t = a.trades[k]
        reserved = a.available
        for row in ((True, 99, 0), (1, 99.0, 0), (1, 99, False)):
            with self.subTest(row=row):
                snap = Snapshot(x, 1, 0, 1, 95, {"buy": row})
                self.assertFalse(a.entry_terminal(k, snap, status="CANCELLED", verified=True))
                self.assertEqual((t.pending, a.available), (29, reserved))
        self.assertTrue(a.fill(k, x, "late", 2, 98))
        valid = Snapshot(x, 3, 0, 3, 95, dict(t.fills))
        self.assertTrue(a.entry_terminal(k, valid, status="CANCELLED", verified=True))
        self.assertEqual((t.owned, t.pending, a.available), (3, 0, 9705))

    def test_rejected_stop_cannot_release_pending_buy_on_malformed_evidence(self):
        a = self.account
        x = self.stocks[0]
        k = self.enter(x)
        self.assertTrue(a.fill(k, x, "buy", 1, 99))
        bad = Snapshot(x, 1, 0, 0, 95, {"buy": (True, 99, False)})
        self.assertEqual(a.protection_rejected(k, bad), 0)
        self.assertEqual((a.trades[k].pending, a.available), (29, 7001))
        good = Snapshot(x, 1, 0, 0, 95, dict(a.trades[k].fills))
        self.assertEqual(a.protection_rejected(k, good), 1)

    def test_stale_protection_rejection_does_not_disarm_new_occurrence(self):
        a = self.account
        x = self.stocks[0]
        old = self.enter(x)
        flat = Snapshot(x, 0, 0, 0, 95, {})
        self.assertTrue(a.entry_terminal(old, flat, status="CANCELLED", verified=True))
        a.start_trading(x)
        self.assertEqual(a.protection_rejected(old, flat), 0)
        self.assertIn(x, a.armed)
        plan = Plan(x, "second", self.selection.sources(x), 100, 120, 98, 95, 100, 1)
        self.assertIsNotNone(a.confirm(plan, x, 102, 99, True, "break"))

    def test_replayed_commands_for_closed_trade_leave_reentry_armed(self):
        for stock, strict in zip(self.stocks, (False, True)):
            with self.subTest(require_exit_receipts=strict):
                a = self.account
                a.require_exit_receipts = strict
                original = Plan(stock, "manual", frozenset(), 100, 120, 98, 95, 100, 1)
                old = a.buy_and_manage(original, 101, 99)
                flat = Snapshot(stock, 0, 0, 0, 95, {})
                self.assertTrue(a.entry_terminal(old, flat, status="CANCELLED", verified=True))
                a.start_trading(stock)
                reserved = a.available
                self.assertEqual(a.exit_and_end(old), 0)
                self.assertIn(stock, a.armed)
                self.assertIsNone(a.buy_and_manage(original, 102, 99))
                self.assertIn(stock, a.armed)
                self.assertEqual(a.available, reserved)
                fresh = Plan(stock, "fresh", self.selection.sources(stock), 102, 120, 98, 95, 100, 1)
                self.assertIsNotNone(a.confirm(fresh, stock, 103, 99, True, "break"))
                self.assertEqual(a.available, reserved - 100)

    def test_stop_reappearing_after_rejection_requires_new_terminal_evidence(self):
        from dataclasses import replace
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from src.strategies.ross_momentum.three_engine_replay import (
            ExitRecovery, RossSimFrame, RossSimSession,
        )

        for path in ("stop", "replace", "batch", "restart", "snapshot", "snapshot_batch"):
            stock, other = self.stocks[:2]
            with self.subTest(path=path):
                self.account = ActiveTrading(self.selection, 10000, lambda plan, *_: plan.size)
                a = self.account
                unrelated = self.enter(other, size=2)
                key = self.enter(stock, size=1)
                self.assertTrue(a.fill(key, stock, "entry", 1, 99))
                self.assertTrue(a.reconcile(key, stock, 1, 0, 1, verified=True))
                self.assertTrue(a.request_exit(key, "manual"))
                t = a.trades[key]
                flat_orders = Snapshot(stock, 1, 0, 0, 95, dict(t.fills))
                clear = ExitReceipt(key, 0, 1, flat_orders, 0, 0, False, "CLEAR", True)
                self.assertEqual(a.settle_exit(key, clear), 1)
                rejected = replace(clear, attempt=1, revision=2, status="REJECTED")
                self.assertEqual(a.settle_exit(key, rejected), 0)
                conflict = replace(rejected, revision=3, working_stop=1,
                                   snapshot=replace(flat_orders, covered=1))
                if path in ("snapshot", "snapshot_batch"):
                    # Open-order counts claim zero but the same revision's
                    # inventory reports protection for the entire position.
                    conflict = replace(conflict, working_stop=0)
                if path == "restart":
                    clock = datetime.fromtimestamp(102, timezone.utc)
                    update = ExitRecovery(conflict, datetime.fromtimestamp(103, timezone.utc))
                    a._recover_exit(key, update, clock)
                elif path in ("batch", "snapshot_batch"):
                    session = RossSimSession(cash=10000, history=lambda *_: None, entry_guard=None,
                                             risk=SimpleNamespace(assess_simulated_trade_intent=lambda *_: None))
                    session.account = a
                    a.entry_asks = {}
                    a.recovery_only = True
                    session.advance(RossSimFrame(103, (), None, {}, {},
                                    exit_receipts=(conflict, replace(rejected, revision=3))))
                    self.assertEqual(session.exit_quantities, {})
                else:
                    if path == "replace":
                        conflict = replace(rejected, revision=3, replace_pending=True)
                    self.assertEqual(a.settle_exit(key, conflict), 0)
                retry = replace(clear, attempt=1, revision=4)
                self.assertEqual(a.settle_exit(key, retry, retry=True), 0)
                self.assertEqual(a.trades[unrelated].pending, 2)
                self.assertEqual((t.exit_attempt, t.owned, a.available), (1, 1, 9701))
                self.assertEqual(a.settle_exit(key, replace(rejected, revision=5, status="CANCELLED")), 0)
                retry = replace(retry, revision=6)
                self.assertEqual(a.settle_exit(key, retry, retry=True), 1)
                self.assertEqual(a.settle_exit(key, retry, retry=True), 0)
