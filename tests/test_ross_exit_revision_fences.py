"""Independent SIM exit receipts across frames, concurrent roots and restarts."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitReceipt, ExitRecovery, Plan, RossSimFrame, RossSimSession,
    Snapshot, Trade,
)


class ExitRevisionTest(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        self.now = int(self.at.timestamp())
        self.session = RossSimSession(cash=50000, history=lambda *_: (),
            risk=SimpleNamespace(assess_simulated_trade_intent=lambda *_: None), entry_guard=None)
        self.account = self.session.account
        self.account.recovery_only = self.account.require_exit_receipts = True
        self.account.decision_at = self.at
        self.first = self.open_trade("AAA", 11)

    def open_trade(self, symbol, cid):
        stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
        plan = Plan(stock, "ABCD:1", frozenset(), self.now, self.now+60, 302, 298, 304, 2)
        key = plan.key
        fills = {"buy-" + symbol: (2, 303, 0)}
        self.account.trades[key] = Trade(plan, 2, fills, covered=2)
        self.account.seen.add(key)
        self.account.reasons[key] = set()
        self.assertTrue(self.account.request_exit(key, "STOP_TEST"))
        return ExitReceipt(key, 0, 1, Snapshot(stock, 2, 0, 0, 298, fills.copy()), 0, 0, False, "CLEAR", True)

    def advance(self, *receipts):
        self.now += 1
        self.session.advance(RossSimFrame(self.now, (), None, {}, {}, exit_receipts=receipts))
        return dict(self.session.exit_quantities)

    def test_split_conflict_cannot_release_another_sell(self):
        r = self.first
        self.assertFalse(self.advance(replace(r, working_stop=2, snapshot=replace(r.snapshot, covered=2))))
        self.assertFalse(self.advance(replace(r, status="WORKING", working_exit=1)))
        other = self.open_trade("BBB", 12)
        self.assertEqual(self.advance(replace(r, revision=2), other), {other.key: 2})
        self.assertEqual(self.account.trades[r.key].exit_phase, "CONFLICT")
        self.assertEqual(self.account.trades[r.key].exit_attempt, 0)

    def test_mixed_batch_and_split_batch_have_same_fence(self):
        r = self.first
        self.assertFalse(self.advance(r, replace(r, status="WORKING", working_exit=1)))
        self.assertFalse(self.advance(replace(r, revision=2)))
        self.assertEqual(self.account.trades[r.key].exit_phase, "CONFLICT")

    def test_filled_report_with_inventory_blocks_checkpoint(self):
        r = self.first
        self.advance(replace(r, replace_pending=True))
        self.advance(replace(r, status="FILLED"))
        with patch.object(ActiveTrading, "_risk_checkpoint", return_value=None):
            saved = self.account.disconnect()
        with patch.object(ActiveTrading, "_recover_risk"), self.assertRaises(ValueError):
            ActiveTrading.resume_owned(self.account.selection, None, saved, {
                r.key: ExitRecovery(replace(r, revision=2), self.at + timedelta(seconds=4))})

    def test_repeated_stop_only_is_not_a_managed_sell(self):
        r = self.first
        stop = replace(r, working_stop=2, snapshot=replace(r.snapshot, covered=2))
        self.assertFalse(self.advance(stop))
        self.assertFalse(self.advance(stop))
        self.assertEqual(self.advance(replace(r, revision=2)), {r.key: 2})
        self.assertEqual(self.advance(replace(r, revision=2)), {})

    def test_pending_exit_restart_preserves_revision_and_attempt(self):
        r = self.first
        self.assertEqual(self.advance(r), {r.key: 2})
        with patch.object(ActiveTrading, "_risk_checkpoint", return_value=None):
            saved = self.account.disconnect()
        current = replace(r, revision=2, attempt=1, status="WORKING", working_exit=2)
        receipt = ExitRecovery(current, self.at + timedelta(seconds=2))
        with patch.object(ActiveTrading, "_recover_risk"):
            restored = ActiveTrading.resume_owned(self.account.selection, None, saved, {r.key: receipt})
        self.assertTrue(restored.recovery_only)
        self.assertEqual(restored.settle_exit(r.key, replace(current, status="REJECTED", working_exit=0)), 0)
        self.assertEqual(restored.settle_exit(r.key, replace(r, revision=3, attempt=1), retry=True), 0)
        self.assertEqual(restored.trades[r.key].exit_attempt, 1)

    def test_partial_stop_before_clear_sells_only_remainder(self):
        r = self.first
        stock = r.snapshot.stock
        self.assertTrue(self.account.stop_fill(r.key, stock, "stop-1", 1, 298))
        self.assertFalse(self.account.stop_fill(r.key, stock, "stop-1", 1, 298))
        self.assertFalse(self.advance(r))
        t = self.account.trades[r.key]
        revised = replace(r.snapshot, owned=1, executions=t.fills.copy())
        clear = replace(r, revision=2, snapshot=revised)
        self.assertEqual(self.advance(clear), {r.key: 1})
        self.assertFalse(self.advance(clear))
        self.assertEqual(t.exit_origins, {"stop-1": 0})

    def test_competing_report_requires_new_terminal_before_retry(self):
        r = self.first
        self.assertEqual(self.advance(r), {r.key: 2})
        rejected = replace(r, revision=2, attempt=1, status="REJECTED")
        self.assertFalse(self.advance(rejected))
        self.assertFalse(self.advance(replace(rejected, working_exit=2, status="WORKING")))
        settle = self.account.settle_exit
        self.assertEqual(settle(r.key, replace(r, revision=3, attempt=1), retry=True), 0)
        self.assertEqual(settle(r.key, replace(rejected, revision=4)), 0)
        clear = replace(r, revision=5, attempt=1)
        self.assertEqual(settle(r.key, clear, retry=True), 2)
        self.assertEqual(settle(r.key, clear, retry=True), 0)

    def test_restart_after_partial_stop_does_not_replay_execution(self):
        r = self.first
        with patch.object(ActiveTrading, "_risk_checkpoint", return_value=None):
            saved = self.account.disconnect()
        executions = dict(r.snapshot.executions, protective=(-1, 298, 1))
        snap = replace(r.snapshot, owned=1, covered=1, executions=executions)
        update = ExitRecovery(replace(r, snapshot=snap, working_stop=1),
                              self.at + timedelta(seconds=2),
                              {"protective": ("STOP", self.at + timedelta(seconds=1))})
        with patch.object(ActiveTrading, "_recover_risk"):
            restored = ActiveTrading.resume_owned(self.account.selection, None, saved, {r.key: update})
        self.assertFalse(restored.stop_fill(r.key, snap.stock, "protective", 1, 298, 1))
        self.assertEqual(restored.trades[r.key].owned, 1)
        self.assertEqual(restored.settle_exit(r.key, r), 0)
        clear = replace(r, revision=2, snapshot=replace(snap, covered=0))
        self.assertEqual(restored.settle_exit(r.key, clear), 1)
        self.assertEqual(restored.settle_exit(r.key, clear), 0)
