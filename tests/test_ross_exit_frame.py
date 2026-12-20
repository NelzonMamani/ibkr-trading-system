"""Exercise the SIM session independently of membership or a live broker."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitFill, ExitReceipt, Plan, RossSimFrame, RossSimSession, Snapshot,
)


class ExitFrameTests(TestCase):
    def setUp(self):
        self.stock = CandidateIdentity("XYZ", con_id=42, currency="USD")
        self.session = RossSimSession(cash=40000, history=self.fail, entry_guard=self.fail,
            risk=SimpleNamespace(assess_simulated_trade_intent=self.fail))
        selection = self.session.selection
        selection.scan = lambda *args, **kwargs: {}
        self.a = self.session.account = ActiveTrading(selection, 40000, lambda p, *_: p.size)
        self.key = self.a.buy_and_manage(
            Plan(self.stock, "exit", frozenset(), 100, 120, 330, 320, 335, 100), 100, 331)
        self.assertTrue(self.a.fill(self.key, self.stock, "entry", 100, 331))
        self.assertTrue(self.a.reconcile(self.key, self.stock, 100, 0, 100, verified=True))
        self.a.entry_asks = {}
        self.t = self.a.trades[self.key]
        self.assertTrue(self.a.request_exit(self.key, "target"))
        self.clock = 100

    def receipt(self, revision, status="CLEAR", working=0):
        snap = Snapshot(self.stock, self.t.owned, 0, 0, 320, dict(self.t.fills))
        return ExitReceipt(self.key, self.t.exit_attempt, revision, snap, working, 0, False, status, True)

    def step(self, *updates, fills=(), retry=False):
        self.clock += 1
        frame = RossSimFrame(self.clock, (), None, {}, {}, exit_receipts=updates,
                             exit_fills=fills, retry_keys=frozenset([self.key]) if retry else frozenset())
        self.assertFalse(self.session.advance(frame))
        return self.session.exit_quantities.get(self.key, 0)

    def test_working_in_mixed_batch_revokes_old_rejection(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertFalse(self.step(self.receipt(3), self.receipt(4, "WORKING", 100), retry=True))
        self.assertFalse(self.step(self.receipt(5), retry=True))
        self.assertFalse(self.step(self.receipt(6, "CANCELLED")))
        self.assertEqual(self.step(self.receipt(7), retry=True), 100)
        self.assertFalse(self.step(self.receipt(8, "REJECTED")))
        self.assertFalse(self.step(self.receipt(9), retry=True))

    def test_partial_sell_and_stop_before_retry(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        sell = ExitFill(self.key, self.stock, "sell", 30, 340, 1)
        stop = ExitFill(self.key, self.stock, "stop", 35, 319, 0)
        self.assertFalse(self.step(fills=(sell,)))
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertFalse(self.step(self.receipt(3), fills=(stop, stop), retry=True))
        self.assertEqual(self.t.owned, 35)
        self.assertFalse(self.step(self.receipt(4), retry=True))
        self.assertFalse(self.step(self.receipt(5, "CANCELLED")))
        self.assertEqual(self.step(self.receipt(6), retry=True), 35)
        self.assertFalse(self.step(fills=(replace(sell, execution="retry", quantity=35, attempt=2),)))
        self.assertFalse(self.step(self.receipt(7, "FILLED")))
        self.assertTrue(self.t.closed)

    def test_stop_wins_before_initial_clear(self):
        stop = ExitFill(self.key, self.stock, "stop", 100, 319, 0)
        self.assertFalse(self.step(self.receipt(1), fills=(stop,)))
        self.assertFalse(self.step(self.receipt(2, "FILLED")))
        self.assertEqual(self.t.exit_attempt, 0)
        self.assertTrue(self.t.closed)

    def test_future_attempt_quarantines(self):
        bad = ExitFill(self.key, self.stock, "future", 100, 319, 1)
        self.assertFalse(self.step(self.receipt(1), fills=(bad,)))
        self.assertEqual(self.t.exit_phase, "CONFLICT")
        self.assertEqual(self.t.owned, 100)

    def test_same_revision_working_contradicts_rejection(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertFalse(self.step(self.receipt(2, "WORKING", 100)))
        self.assertFalse(self.step(self.receipt(3), retry=True))
        self.assertFalse(self.step(self.receipt(4, "CANCELLED")))
        self.assertEqual(self.step(self.receipt(5), retry=True), 100)

    def test_filled_status_without_execution_cannot_authorize_retry(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertFalse(self.step(self.receipt(3, "FILLED")))
        self.assertFalse(self.step(self.receipt(4), retry=True))
        self.assertEqual(self.t.owned, 100)

    def test_stop_cannot_claim_an_existing_sell(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        sell = ExitFill(self.key, self.stock, "part", 20, 325, 1)
        self.assertFalse(self.step(fills=(sell, replace(sell, attempt=0))))
        self.assertEqual(self.t.owned, 80)
        self.assertEqual(self.t.exit_phase, "CONFLICT")
        self.assertFalse(self.step(self.receipt(2, "CANCELLED")))
        self.assertFalse(self.step(self.receipt(3), retry=True))

    def test_retry_cannot_relabel_partial_after_disk_restart(self):
        from datetime import timedelta
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.strategies.ross_momentum.three_engine_replay import ExitRecovery, Selection

        self.assertEqual(self.step(self.receipt(1)), 100)
        sell = ExitFill(self.key, self.stock, "partial", 30, 325, 1)
        self.assertFalse(self.step(fills=(sell,)))
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertEqual(self.step(self.receipt(3), retry=True), 70)
        working = self.receipt(4, "WORKING", working=70)
        seen = self.a.decision_at + timedelta(seconds=1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "pending.json"
            digest = self.a.save_and_disconnect(path)
            restored = ActiveTrading.restore(Selection(), self.a.risk, path, digest,
                                            {self.key: ExitRecovery(working, seen)})
        t = restored.trades[self.key]
        self.assertFalse(restored.apply_exit_fill(sell))
        self.assertEqual(t.exit_phase, "WORKING")
        self.assertFalse(restored.apply_exit_fill(replace(sell, attempt=2)))
        self.assertEqual(t.exit_phase, "CONFLICT")
        self.assertEqual(t.owned, 70)

    def test_recovery_must_identify_attempt_after_retry(self):
        from datetime import timedelta
        from src.strategies.ross_momentum.three_engine_replay import ExitRecovery, Selection

        self.assertEqual(self.step(self.receipt(1)), 100)
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertEqual(self.step(self.receipt(3), retry=True), 100)
        r = self.receipt(4, "WORKING", working=75)
        snap = replace(r.snapshot, owned=75, executions={**r.snapshot.executions, "part": (-25, 326, 0)})
        seen = self.a.decision_at + timedelta(seconds=1)
        checkpoint = self.a.disconnect()

        def resume(event):
            update = ExitRecovery(replace(r, snapshot=snap), seen, {"part": event})
            return ActiveTrading.resume_owned(Selection(), self.a.risk, checkpoint, {self.key: update})

        for invalid in (("EXIT", seen), ("EXIT", seen, True), ("EXIT", seen, 3), ("STOP", seen, 1)):
            with self.assertRaises(ValueError):
                resume(invalid)
        restored = resume(("EXIT", seen, 2))
        self.assertEqual(restored.trades[self.key].exit_origins, {"part": 2})
        self.assertEqual(restored.trades[self.key].owned, 75)
        self.assertFalse(restored.apply_exit_fill(ExitFill(self.key, self.stock, "part", 25, 326, 2)))
        self.assertEqual(restored.trades[self.key].exit_phase, "WORKING")

    def test_unscoped_sell_after_retry_needs_review(self):
        self.assertEqual(self.step(self.receipt(1)), 100)
        self.assertFalse(self.step(self.receipt(2, "REJECTED")))
        self.assertEqual(self.step(self.receipt(3), retry=True), 100)
        self.assertFalse(self.a.fill(self.key, self.stock, "ambiguous", -10, 323))
        self.assertEqual(self.t.exit_phase, "CONFLICT")
        self.assertEqual(self.t.owned, 100)
