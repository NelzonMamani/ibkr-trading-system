"""P01 SIM integration at the pending setup and registry boundary."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum import three_engine_replay as replay


class PendingWarningTests(TestCase):
    def setUp(self):
        self.x = CandidateIdentity("XYZ", con_id=42, currency="USD")
        self.s = replay.RossSimSession(cash=40000, history=self.fail, entry_guard=self.fail,
            risk=SimpleNamespace(assess_simulated_trade_intent=self.fail))
        self.s.selection.pin("XYZ", lambda _: [self.x])
        self.s.account.start_trading(self.x)
        self.plan = replay.Plan(self.x, "pullback", frozenset({"manual"}), 100, 120, 330, 320, 335, 100)
        self.s.pending[self.x] = self.plan
        self.s.monitor.confirm_bar = Mock(return_value=None)
        self.inputs = object()
        self.s.monitor.recognize = Mock(return_value=(self.inputs, ()))

        def scan(*args, **kwargs):
            self.s.selection.risk_facts[self.x] = (18., 6., 8.)
            return {}

        self.s.selection.scan = scan

    def advance(self, now, terms=False, prepare=False):
        clock = datetime.fromtimestamp(now, timezone.utc)
        quote = replay.ReplayQuote(self.x, 331, clock, clock, "LAST_TRADE")
        frame = replay.RossSimFrame(now, (), None, {self.x: quote},
            {self.x: (120, 335, 100)} if prepare else {},
            manual_rows=((self.x, {"ask": 3.31}),), family_terms={self.x: None} if terms else {})
        with patch.object(replay, "_quote_rejection", return_value=None):
            self.assertEqual(self.s.advance(frame), ())

    def test_warning_without_family_terms_retires_occurrence(self):
        warning = SimpleNamespace(detected=True, signal_class="RISK_OFF")
        self.s.monitor.recognize.return_value = self.inputs, (warning,)
        with patch.object(replay.SetupMonitor, "prepare", side_effect=AssertionError("reprepared")):
            self.advance(110, prepare=True)
        self.assertEqual(self.s.last_decisions[self.plan.key], ("ROSS_SIM_RISK_OFF",))
        self.assertIn(self.plan.key, self.s.account.seen)
        self.assertNotIn(self.x, self.s.pending)
        self.assertNotIn(self.x, self.s.account.entry_asks)
        self.assertNotIn(self.x, self.s.selection.risk_facts)
        self.s.monitor.recognize.return_value = self.inputs, ()
        with patch.object(replay.SetupMonitor, "prepare", return_value=self.plan):
            self.advance(111, prepare=True)
        self.assertNotIn(self.x, self.s.pending)
        self.s.monitor.confirm_bar.assert_not_called()
        self.assertFalse(self.s.account.trades)

    def test_flag_blocks_explicit_family_and_pending_together(self):
        warning = SimpleNamespace(detected=True, signal_class="OTHER", risk_flags=("RISK_OFF",))
        self.s.monitor.recognize.return_value = self.inputs, (warning,)
        self.advance(110, terms=True)
        self.s.monitor.recognize.assert_called_once()
        self.s.monitor.confirm_bar.assert_not_called()
        self.assertEqual(self.s.rejected[self.x.key], "ROSS_SIM_RISK_OFF")

    def test_transient_outage_rechecks_and_uses_reviewed_inputs(self):
        self.s.monitor.recognize.side_effect = replay.HistoryUnavailable("history")
        self.advance(110)
        self.assertEqual(self.s.rejected[self.x.key], "ROSS_SIM_HISTORY_UNAVAILABLE")
        self.s.monitor.confirm_bar.assert_not_called()
        self.assertNotIn(self.plan.key, self.s.account.seen)
        self.s.monitor.recognize.side_effect = None
        self.advance(111)
        self.s.monitor.confirm_bar.assert_called_once()
        self.assertIs(self.s.monitor.confirm_bar.call_args.kwargs["registry_inputs"], self.inputs)
        self.assertEqual(self.s.monitor.recognize.call_count, 2)

    def test_warning_during_quote_gap_still_retires_setup(self):
        warning = SimpleNamespace(detected=True, signal_class="RISK_OFF")
        self.s.monitor.recognize.return_value = self.inputs, (warning,)
        self.assertEqual(self.s.advance(replay.RossSimFrame(110, (), None, {}, {})), ())
        self.assertIn(self.plan.key, self.s.account.seen)
        self.assertNotIn(self.x, self.s.pending)
        self.s.monitor.confirm_bar.assert_not_called()

    def test_five_watchers_isolate_outage_and_warning_before_serial_confirmation(self):
        from threading import Barrier, get_ident

        stocks = [CandidateIdentity("SIM" + str(i), con_id=i, currency="USD") for i in range(1, 6)]
        gate = Barrier(5, timeout=5)
        owner = get_ident()
        confirmed = []
        session = replay.RossSimSession(cash=40000, setup_workers=5, history=self.fail,
            entry_guard=self.fail, risk=SimpleNamespace(assess_simulated_trade_intent=self.fail))
        clock = datetime.fromtimestamp(110, timezone.utc)

        def scan(*args, **kwargs):
            session.selection.refresh(stocks)
            session.selection.risk_facts.update(dict.fromkeys(stocks, (18., 6., 8.)))
            return {}

        def recognize(monitor, stock, when, row):
            self.assertNotEqual(get_ident(), owner)
            self.assertEqual(when, clock)
            self.assertEqual(row["symbol"], stock.symbol)
            gate.wait()
            if stock == stocks[1]:
                raise replay.HistoryUnavailable(stock.key)
            warning = SimpleNamespace(detected=stock == stocks[3], signal_class="RISK_OFF")
            return stock, (warning,)

        def confirm(account, plan, **kwargs):
            self.assertEqual(get_ident(), owner)
            self.assertEqual(kwargs["registry_inputs"], plan.stock)
            confirmed.append(plan.stock)

        session.selection.scan = scan
        session.monitor.confirm_bar = confirm
        for stock in stocks:
            session.pending[stock] = replay.Plan(stock, "micro", frozenset({"automatic"}),
                                                 100, 120, 330, 320, 335, 100)
        rows = tuple((s, {"symbol": s.symbol, "ask": 3.31}) for s in stocks)
        quotes = {s: replay.ReplayQuote(s, 331, clock, clock, "LAST_TRADE") for s in stocks}
        frame = replay.RossSimFrame(110, rows, None, quotes, {}, family_terms=dict.fromkeys(stocks))
        with patch.object(replay.SetupMonitor, "recognize", recognize), patch.object(
                replay, "_quote_rejection", return_value=None):
            self.assertEqual(session.advance(frame), ())
        self.assertEqual(confirmed, stocks[::2])
        self.assertEqual(session.rejected, {stocks[1].key: "ROSS_SIM_HISTORY_UNAVAILABLE",
                                            stocks[3].key: "ROSS_SIM_RISK_OFF"})
        self.assertIn(stocks[1], session.pending)
        self.assertNotIn(stocks[3], session.pending)
        self.assertEqual(set(session.account.entry_asks), set(stocks[::2]))
        self.assertEqual(session.account.available, 40000)
