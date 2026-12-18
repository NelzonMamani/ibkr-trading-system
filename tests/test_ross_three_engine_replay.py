"""Architecture v1 XYZ acceptance replay. No external market or broker."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, Plan, Selection, SetupMonitor, Snapshot, ReplayQuote,
)


def xyz(n):
    return CandidateIdentity("XYZ", con_id=n, currency="USD")


X, Y = xyz(42), xyz(43)
NOW = 1800000000


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc)


def load(stock, frames):
    assert frames == ("1m", "10s")
    bars = [Candle(o, h, l, c, 1000, stamp(NOW - 50 + 10 * i))
            for i, (o, h, l, c) in enumerate([
                (3., 3.08, 3., 3.05), (3.05, 3.2, 3.05, 3.19),
                (3.19, 3.30, 3.18, 3.29), (3.29, 3.30, 3.24, 3.26),
                (3.26, 3.28, 3.25, 3.27)])]
    minute = Candle(3., 3.30, 3., 3.29, 6000, stamp(NOW - 60))
    return SimpleNamespace(symbol=stock.symbol, candidate_identity=stock,
                           observed_at_utc=stamp(NOW), candles=bars, data_quality_flags=[],
                           indicators=SimpleNamespace(ema9=3.20),
                           timeframe_candles={"10s": bars, "1m": [minute]})


def account(selection, cash=40000):
    return ActiveTrading(selection, cash, lambda plan, price, funds: plan.size)


def prepare(selection, loader=load):
    return SetupMonitor(selection, loader).prepare(
        X, now=NOW, expires=NOW + 20, limit=332, size=100)


class Replay(unittest.TestCase):
    def replay(self, manual):
        s = Selection()
        if manual:
            s.pin("xyz", lambda _: [X])
        else:
            s.refresh([X])
        a = account(s)
        a.start_trading(X)
        p = prepare(s)
        self.assertEqual(p.sources, {"manual" if manual else "automatic"})
        self.assertEqual((p.trigger, p.stop, a.available), (330, 324, 40000))
        self.assertIsNone(a.confirm(p, Y, NOW, 331, True, "other"))
        self.assertIsNone(a.confirm(p, X, NOW, 330, True, "wait"))
        k = a.confirm(p, X, NOW + 1, 331, True, "fast")
        self.assertIsNone(a.confirm(p, X, NOW + 1, 331, True, "regular"))
        self.assertTrue({"fast", "regular"} <= a.reasons[k])
        t = a.trades[k]
        self.assertEqual((t.owned, a.available), (0, 6800))
        self.assertFalse(a.fill(k, Y, "a", 30, 331))
        self.assertTrue(a.fill(k, X, "a", 30, 331))
        self.assertFalse(a.fill(k, X, "a", 30, 331))
        self.assertTrue(t.frozen)
        self.assertFalse(a.reconcile(k, X, 30, 70, 0, verified=True))
        self.assertTrue(a.reconcile(k, X, 30, 70, 30, verified=True))
        self.assertEqual((t.owned, t.pending, t.covered, a.available), (30, 70, 30, 6830))
        s.refresh([])
        s.manual.clear()
        self.assertTrue(a.fill(k, X, "b", 70, 331))
        self.assertTrue(a.reconcile(k, X, 100, 0, 100, verified=True))
        self.assertEqual(a.exit_and_end(k), 100)
        self.assertEqual(a.exit_and_end(k), 0)
        self.assertTrue(a.fill(k, X, "out", -100, 340, 5))
        self.assertFalse(t.closed)
        self.assertTrue(a.reconcile(k, X, 0, 0, 0, verified=True))
        self.assertEqual((t.closed, a.available), (True, 40895))
        return k, t.fills, a.available

    def test_equivalent_routes(self):
        self.assertEqual(self.replay(False), self.replay(True))

    def test_alert_expiry_slippage_and_data(self):
        s = Selection()
        s.pin("XYZ", lambda _: [X])
        self.assertIsNone(prepare(s, lambda *args: load(Y, args[1])))
        bad = load(X, ("1m", "10s"))
        bad.timeframe_candles["1m"].clear()
        self.assertIsNone(prepare(s, lambda *_: bad))
        for armed, price, age in [(False, 331, 1), (True, 336, 1), (True, 331, 20)]:
            a = account(s)
            if armed:
                a.start_trading(X)
            self.assertIsNone(a.confirm(prepare(s), X, NOW + age, price, True, "fast"))
            self.assertFalse(a.trades)

    def test_capacity_and_identity(self):
        s = Selection()
        s.refresh([xyz(i) for i in range(1, 20)])
        with self.assertRaises(ValueError):
            s.pin("XYZ", lambda _: [X, Y])
        s.pin("XYZ", lambda _: [X, Y], 42)
        self.assertEqual((len(s.watch), len(s.focus), s.sources(X)), (15, 5, {"manual"}))
        s.refresh([X, X, Y])
        self.assertEqual(s.focus, (X, Y))
        self.assertEqual(s.sources(X), {"manual", "automatic"})

    def test_concurrent_grants(self):
        s = Selection()
        s.refresh([X, Y])
        a = account(s, 10000)

        def enter(stock):
            a.start_trading(stock)
            p = Plan(stock, "one", s.sources(stock), NOW, NOW + 5, 68, 65, 70, 100)
            return a.confirm(p, stock, NOW, 69, True, "fast")

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(map(bool, pool.map(enter, (X, Y)))), 1)
        self.assertEqual(a.available, 3000)

    def test_direct_correction_cancel_race(self):
        s = Selection()
        a = account(s)
        p = Plan(X, "direct", frozenset(), NOW, NOW + 5, 330, 324, 332, 100)
        k = a.buy_and_manage(p, NOW, 329)
        self.assertFalse(a.armed)
        self.assertEqual(a.stop_new_entries(X), [k])
        self.assertEqual(a.exit_and_end(k), 0)
        a.fill(k, X, "a", 30, 329)
        a.fill(k, X, "a", 31, 330, correction=True)
        self.assertFalse(a.reconcile(k, X, 30, 0, 30, verified=True))
        self.assertEqual(a.trades[k].pending, 69)
        self.assertTrue(a.reconcile(k, X, 31, 0, 31, verified=True))
        self.assertEqual(a.exit_and_end(k), 31)

    def test_disconnect_resume_covered_partial(self):
        s = Selection()
        a = account(s)
        p = Plan(X, "direct", frozenset(), NOW, NOW + 5, 330, 324, 332, 100)
        k = a.buy_and_manage(p, NOW, 331)
        a.fill(k, X, "a", 30, 331)
        a.reconcile(k, X, 30, 70, 30, verified=True)
        checkpoint = a.disconnect()
        with self.assertRaises(RuntimeError):
            a.fill(k, X, "b", 70, 331)
        fills = {"a": (30, 331, 0)}
        good = Snapshot(X, 30, 70, 30, 324, fills)
        for snapshot in ({}, {k: good, "external": good},
                         {k: Snapshot(Y, 30, 70, 30, 324, fills)},
                         {k: Snapshot(X, 30, 70, 0, 324, fills)},
                         {k: Snapshot(X, 30, 70, 30, 323, fills)},
                         {k: Snapshot(X, 30, 70, 30, 324, {})}):
            with self.assertRaises(ValueError):
                ActiveTrading.resume_owned(s, a.risk, checkpoint, snapshot)
        b = ActiveTrading.resume_owned(s, a.risk, checkpoint, {k: good})
        self.assertFalse(b.armed)
        self.assertFalse(b.fill(k, X, "a", 30, 331))
        self.assertEqual(b.available, 6830)
        self.assertTrue(b.fill(k, X, "b", 70, 331))
        self.assertEqual(b.trades[k].owned, 100)

    def test_contract_history_to_simulated_risk(self):
        from src.risk.risk_engine import SimulationRiskAssessment

        s = Selection()
        s.pin("XYZ", lambda _: [X])
        calls = []

        def history(stock, frames):
            data = load(stock, frames)
            minutes = [Candle(3., 3.05, 2.98, 3.02, 5000, stamp(NOW - n * 60))
                       for n in range(25, 1, -1)]
            data.timeframe_candles["1m"][:0] = minutes
            return stock, "RTH_OPEN", stamp(NOW), data.timeframe_candles

        class RiskProbe:
            def assess_simulated_trade_intent(self, intent, *, assessed_at, exposure):
                calls.append((intent, assessed_at, exposure))
                return SimulationRiskAssessment(True, 7, ())

        monitor = SetupMonitor.from_history(s, history)
        plan = monitor.prepare(X, now=NOW, expires=NOW + 20, limit=332, size=100)
        self.assertIsNotNone(plan)
        a = ActiveTrading(s, 40000, RiskProbe())
        a.start_trading(X)
        k = a.confirm(plan, X, NOW + 1, 331, True, "break")
        self.assertEqual(a.trades[k].grant, 7)
        intent, assessed, exposure = calls[0]
        self.assertTrue(intent.synthetic)
        self.assertEqual((intent.entry_price, intent.stop_loss_price), (3.32, 3.24))
        self.assertEqual(intent.setup_metadata["con_id"], 42)
        self.assertEqual(assessed, stamp(NOW + 1))
        self.assertEqual(exposure.occupied_slots, 0)
        other = Plan(Y, "direct", frozenset(), NOW, NOW + 20, 330, 324, 332, 100)
        a.buy_and_manage(other, NOW + 2, 331)
        self.assertEqual(calls[1][2].occupied_slots, 1)
        self.assertEqual(str(calls[1][2].committed_notional), "23.24")

    def test_rejected_stop_waits_for_confirmed_cancel(self):
        a = account(Selection())
        p = Plan(X, "reject", frozenset(), NOW, NOW + 20, 330, 324, 332, 100)
        k = a.buy_and_manage(p, NOW, 331)
        a.fill(k, X, "a", 30, 331)
        fills = {"a": (30, 331, 0)}
        self.assertEqual(a.protection_rejected(k, Snapshot(X, 30, 70, 0, 324, fills)), 0)
        self.assertTrue(a.trades[k].frozen)
        self.assertEqual(a.trades[k].pending, 70)
        a.fill(k, X, "late", 5, 332)
        self.assertEqual(a.protection_rejected(k, Snapshot(X, 30, 0, 0, 324, fills)), 0)
        fills["late"] = (5, 332, 0)
        snapshot = Snapshot(X, 35, 0, 0, 324, fills)
        self.assertEqual(a.protection_rejected(k, snapshot), 35)
        self.assertEqual(a.protection_rejected(k, snapshot), 0)
        self.assertTrue(a.fill(k, X, "exit", -35, 323))
        self.assertTrue(a.reconcile(k, X, 0, 0, 0, verified=True))

    def test_fresh_process_sim_recovery(self):
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        a = account(Selection())
        p = Plan(X, "restart", frozenset(), NOW, NOW + 20, 330, 324, 332, 100)
        k = a.buy_and_manage(p, NOW, 331)
        a.fill(k, X, "a", 30, 331)
        self.assertTrue(a.reconcile(k, X, 30, 70, 30, verified=True))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sim.json"
            digest = a.save_and_disconnect(path)
            with self.assertRaises(ValueError):
                ActiveTrading.restore(Selection(), a.risk, path, digest, {})
            script = """
import sys
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import ActiveTrading, Selection, Snapshot
stock = CandidateIdentity("XYZ", con_id=42, currency="USD")
key = (stock.key, "restart")
snapshot = Snapshot(stock, 30, 70, 30, 324, {"a": (30, 331, 0)})
a = ActiveTrading.restore(Selection(), lambda *_: 0, sys.argv[1], sys.argv[2], {key: snapshot})
assert not a.armed and a.available == 6830
assert not a.fill(key, stock, "a", 30, 331)
assert a.fill(key, stock, "b", 70, 331)
assert a.reconcile(key, stock, 100, 0, 100, verified=True)
assert a.exit_and_end(key) == 100
"""
            subprocess.run([sys.executable, "-c", script, str(path), digest],
                           cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "changed"):
                ActiveTrading.restore(Selection(), a.risk, path, digest, {})

    def test_confirm_on_next_closed_bar_uses_detector_volume_and_live_ask(self):
        for manual in (False, True):
            for volume, ask, low, accepted in (
                    (2000, 331, 3.25, True), (10, 331, 3.25, False),
                    (2000, 336, 3.25, False), (2000, 331, 3.24, False)):
                with self.subTest(manual=manual, volume=volume, ask=ask, low=low):
                    s = Selection()
                    if manual:
                        s.pin("XYZ", lambda _: [X])
                    else:
                        s.refresh([X])
                    a = account(s)
                    a.start_trading(X)
                    data = load(X, ("1m", "10s")).timeframe_candles
                    data["1m"][:0] = [
                        Candle(3., 3.05, 2.98, 3.02, 5000, stamp(NOW - n * 60))
                        for n in range(25, 1, -1)]
                    data["10s"][-1] = Candle(3.27, 3.28, 3.25, 3.26, 900, stamp(NOW - 10))
                    now = NOW

                    def history(stock, frames):
                        return stock, "RTH_OPEN", stamp(now), data

                    monitor = SetupMonitor.from_history(s, history)
                    plan = monitor.prepare(X, now=NOW, expires=NOW + 20, limit=332, size=100)
                    self.assertIsNotNone(plan)
                    data["10s"].append(Candle(3.26, 3.32, low, 3.31, volume, stamp(NOW)))
                    now += 10
                    for stock, trade, received in [(Y, now, now), (X, now + 1, now),
                                                   (X, now, now - 1), (X, now, now + 1)]:
                        bad = ReplayQuote(stock, ask, stamp(trade), stamp(received), "LAST_TRADE")
                        self.assertIsNone(monitor.confirm_bar(a, plan, now=now, quote=bad))
                    quote = ReplayQuote(X, ask, stamp(now), stamp(now), "LAST_TRADE")
                    result = monitor.confirm_bar(a, plan, now=now, quote=quote)
                    self.assertEqual(result is not None, accepted)
                    self.assertIsNone(monitor.confirm_bar(a, plan, now=now, quote=quote))
                    self.assertEqual(len(a.trades), int(accepted))

    def test_real_ross_overlay_veto_retains_reason_and_cash(self):
        from unittest.mock import Mock, patch
        from src.models.risk_decision import ROSS_BLOCK_LOW_RVOL
        from src.risk.risk_engine import RiskEngine
        from src.strategies.ross_momentum.ross_momentum_risk_overlay import (
            RiskContext, RossMomentumRiskOverlay,
        )

        settings = dict(ROSS_RISK_MIN_GAP=10, ROSS_RISK_MAX_GAP=100,
                        ROSS_RISK_FLOAT_CEILING=20, ROSS_RISK_RVOL_FLOOR=5,
                        ROSS_RISK_CONFIDENCE_FLOOR=0.5, ROSS_RISK_COOLDOWN_TICKS=2,
                        ROSS_RISK_MAX_ATTEMPTS_PER_SYMBOL=3)
        with patch("src.strategies.ross_momentum.ross_momentum_risk_overlay.get_config",
                   side_effect=settings.__getitem__):
            overlay = RossMomentumRiskOverlay(event_collector=Mock())

        engine = object.__new__(RiskEngine)
        engine._ross_strategy_names = {"RossMomentumStrategy"}

        def evaluate(intent, **kwargs):
            self.assertEqual(intent.strategy_name, "RossMomentumStrategy")
            self.assertEqual(intent.tick, 8)
            self.assertEqual(kwargs["simulation_exposure"].occupied_slots, 0)
            return overlay.evaluate(intent, RiskContext(current_tick=intent.tick))

        engine._evaluate_trade_intent = evaluate
        s = Selection()
        s.risk_facts[X] = (18.0, 4.99, 8.0)
        a = ActiveTrading(s, 40000, engine)
        a.risk_tick = 8
        plan = Plan(X, "veto", frozenset(), NOW, NOW + 20, 330, 324, 332, 100, 0.9)
        self.assertIsNone(a.buy_and_manage(plan, NOW, 331))
        self.assertEqual(a.risk_reasons[plan.key], (ROSS_BLOCK_LOW_RVOL,))
        self.assertEqual(a.available, 40000)
        self.assertFalse(a.trades)

    def test_real_daily_governor_uses_terminal_fills_once_and_resets_by_day(self):
        from unittest.mock import patch
        from src.core.daily_risk_governor import DailyRiskGovernor
        from datetime import timedelta

        config = {"DAILY_RISK_MAX_LOSS_AMOUNT": 10.0, "DAILY_RISK_GOVERNOR_ENABLED": True,
                  "DAILY_RISK_TIMEZONE": "America/New_York"}
        when = datetime(2026, 12, 18, 0, 5, tzinfo=timezone.utc)
        clock = int(when.timestamp())
        a = account(Selection())
        a.frame_epoch = clock
        plan = Plan(X, "daily", frozenset(), clock, clock + 15, 330, 320, 332, 100)
        key = a.buy_and_manage(plan, clock, 331)
        assert a.fill(key, X, "in", 100, 331, 25)
        assert a.reconcile(key, X, 100, 0, 100, verified=True)
        assert a.exit_and_end(key) == 100
        assert a.fill(key, X, "out", -100, 321, 25)
        assert not a.closed_outcomes(clock)
        assert a.reconcile(key, X, 0, 0, 0, verified=True)
        assert a.reconcile(key, X, 0, 0, 0, verified=True)
        rows = a.closed_outcomes(clock)
        self.assertEqual(len(rows), 1)
        with patch("src.core.daily_risk_governor.get_config", side_effect=config.get):
            governor = DailyRiskGovernor()
            for _ in range(2):
                decision = governor.evaluate(run_mode="SIM", now=when, sim_closes=rows)
                self.assertEqual(decision.daily_trade_count, 1)
                self.assertEqual(decision.realized_pnl, -10.50)
                self.assertIn("MAX_DAILY_LOSS_AMOUNT", decision.reasons)
                self.assertTrue(decision.blocks_new_entries)
            tomorrow = governor.evaluate(run_mode="SIM", now=when + timedelta(days=1), sim_closes=rows)
            self.assertEqual(tomorrow.daily_trade_count, 0)
            self.assertEqual(tomorrow.realized_pnl, 0)
            for mode in ("PAPER", "READ_ONLY", "LIVE"):
                with self.assertRaises(ValueError):
                    governor.evaluate(run_mode=mode, now=when, sim_closes=rows)


class FirstComplete(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import timedelta
        config = patch("src.domain.quote_freshness.get_config", return_value=15)
        config.start()
        self.addCleanup(config.stop)
        self.instant = stamp(NOW) + timedelta(milliseconds=137)
        self.row = dict(quote_request_id=17, bid=3.29, ask=3.31, last_price=3.30,
                        quote_timestamp_utc=stamp(NOW), quote_timestamp_source="LAST_TRADE")
        self.receipt = dict(symbol=X.symbol, con_id=X.con_id, request_id=17,
                            market_data_type=1, bid=3.29, ask=3.31, last=3.30,
                            last_trade_epoch=str(NOW), raw_volume="600",
                            requested_utc=stamp(NOW), frozen_utc=self.instant)
        for name in ("bid", "ask", "last", "raw_volume", "market_data_type", "last_trade_epoch"):
            self.receipt[name + "_received_utc"] = self.instant.isoformat()

    def check_receipt(self, at, **changes):
        from src.strategies.ross_momentum.three_engine_replay import first_complete_quote

        return first_complete_quote(X, self.row, dict(self.receipt, **changes), decision_at=at)

    def test_first_complete_before_batch_and_inclusive_boundary(self):
        from datetime import timedelta
        quote, reason = self.check_receipt(self.instant)
        self.assertIsNone(reason)
        self.assertEqual(quote, ReplayQuote(X, 331, stamp(NOW), self.instant, "LAST_TRADE"))
        self.assertIsNone(self.check_receipt(stamp(NOW + 2))[1])
        self.assertEqual(self.check_receipt(stamp(NOW + 2) + timedelta(microseconds=1))[1], "MD_STALE")
        self.assertEqual(self.check_receipt(stamp(NOW + 13))[1], "MD_STALE")
        self.assertEqual(self.check_receipt(stamp(NOW))[1], "MD_SNAPSHOT_ASOF_FUTURE")

    def test_no_late_repair_cross_request_or_future_trade(self):
        for change in (dict(last_trade_epoch=str(NOW + 1)), dict(ask_received_utc=stamp(NOW + 1)),
                       dict(raw_volume_received_utc=None), dict(market_data_type=3), dict(request_id=18),
                       dict(con_id=43), dict(bid=3.32), dict(ask=3.32), dict(raw_volume="NaN"),
                       dict(last_trade_epoch_received_utc=stamp(NOW - 1), requested_utc=stamp(NOW - 2))):
            with self.subTest(change=change):
                self.assertIsNone(self.check_receipt(stamp(NOW + 1), **change)[0])

    def test_direct_entry_obeys_session_quote(self):
        a = account(Selection())
        a.frame_epoch = NOW
        a.entry_asks = {X: 331}
        plan = Plan(X, "direct", frozenset(), NOW, NOW + 20, 330, 324, 332, 100)
        self.assertIsNone(a.buy_and_manage(plan, NOW, 332))
        self.assertEqual(a.risk_reasons[plan.key], ("ROSS_SIM_QUOTE_MISMATCH",))
        self.assertFalse(a.trades)

    def test_first_complete_requires_matching_independent_volume(self):
        self.row["volume_evidence"] = dict(request_id=17, raw_value=601, received_at_utc=self.instant,
                                           market_timestamp_utc=stamp(NOW))
        self.assertEqual(self.check_receipt(self.instant)[1], "ROSS_RECEIPT_VOLUME_MISMATCH")
        self.row["volume_evidence"]["raw_value"] = 600
        self.assertIsNone(self.check_receipt(self.instant)[1])

    def test_parallel_preparation_keeps_order_and_isolates_missing_history(self):
        from threading import Barrier
        from src.strategies.ross_momentum.three_engine_replay import RossSimFrame, RossSimSession

        stocks = [CandidateIdentity("SIM" + str(i), con_id=i, currency="USD") for i in range(1, 7)]
        barrier = Barrier(5, timeout=5)

        def history(stock, frames):
            barrier.wait()
            if stock == stocks[1]:
                raise TimeoutError()
            bars = load(stock, frames).timeframe_candles
            bars["1m"][:0] = [Candle(3., 3.05, 2.98, 3.02, 5000, stamp(NOW - n * 60))
                               for n in range(25, 1, -1)]
            return stock, "RTH_OPEN", self.instant, bars

        risk = SimpleNamespace(assess_simulated_trade_intent=lambda *a, **k: self.fail("unexpected risk"))
        options = dict(cash=40000, history=history, risk=risk, entry_guard=lambda *a: None)
        for invalid in (0, True, 6):
            with self.assertRaises(ValueError):
                RossSimSession(**options, setup_workers=invalid)
        session = RossSimSession(**options, setup_workers=5)
        session.selection.refresh(stocks)
        frame = RossSimFrame(NOW, (), None, {}, {s: (NOW + 20, 332, 100) for s in stocks})
        session._prepare_setups(frame, self.instant)
        self.assertEqual(list(session.pending), [stocks[0], *stocks[2:5]])
        self.assertEqual(session.rejected, {stocks[1].key: "ROSS_SIM_HISTORY_UNAVAILABLE"})
        self.assertEqual(session.account.available, 40000)

    def test_subsecond_frames_and_direct_entry_rejection(self):
        from datetime import timedelta
        from unittest.mock import patch
        from src.strategies.ross_momentum.three_engine_replay import RossSimFrame, RossSimSession

        risk = SimpleNamespace(assess_simulated_trade_intent=lambda *a, **k: self.fail("unexpected risk"))
        session = RossSimSession(cash=40000, history=load, risk=risk, entry_guard=lambda *a: None)

        def scan(selection, ranked, thresholds, *, sim_clock, manual_rows):
            selection.risk_facts = {X: (18., 6., 8.)}
            return {}

        def event(when, **changes):
            return RossSimFrame(NOW, ((X, self.row),), None, {}, {}, decision_at=when,
                                first_complete={X: dict(self.receipt, **changes)})

        with patch.object(Selection, "scan", scan):
            session.advance(event(self.instant))
            self.assertEqual(session.account.entry_asks, {X: 331})
            with self.assertRaises(ValueError):
                session.advance(event(self.instant))
            later = self.instant + timedelta(milliseconds=1)
            session.advance(event(later, request_id=99))
            self.assertEqual(session.rejected[X.key], "ROSS_RECEIPT_IDENTITY_OR_FEED")
            self.assertEqual(session.account.risk_tick, 1)
            self.assertFalse(session.account.entry_asks)
            self.assertFalse(session.selection.risk_facts)
            with self.assertRaises(ValueError):
                session.advance(event(stamp(NOW + 1)))
            plan = Plan(X, "direct", frozenset(), NOW, NOW + 20, 330, 324, 332, 100)
            self.assertIsNone(session.account.buy_and_manage(plan, NOW, 331))
            self.assertEqual(session.account.available, 40000)
