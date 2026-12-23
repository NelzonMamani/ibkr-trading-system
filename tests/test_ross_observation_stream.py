from datetime import datetime, timezone
from decimal import Decimal
import json
from unittest import TestCase

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream

NOW = int(datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc).timestamp())


def stamp(offset):
    return datetime.fromtimestamp(NOW + offset, timezone.utc).isoformat()


class StreamTest(TestCase):
    def setUp(self):
        self.stream = ClosedTradeStream("XYZ", 42, 9, 71)

    def bar(self, offset, prices=(3, 3.2, 2.9, 3.1), size=Decimal(100), delay=0.25):
        return self.stream.push(9, 71, NOW+offset, *prices, size, stamp(offset+5+delay))

    def test_actual_closes_and_single_delivery(self):
        self.assertIsNone(self.bar(0))
        self.assertIsNone(self.bar(0))
        receipt = self.bar(5, (3.1, 3.4, 3, 3.3))
        self.assertEqual(receipt["ohlc"], (3, 3.4, 2.9, 3.3))
        self.assertEqual(receipt["volume"], 200)
        self.assertEqual(receipt["lag_seconds"], 0.25)
        self.assertEqual(receipt["bar_close_utc"], stamp(10))
        self.assertFalse(json.loads(json.dumps(receipt))["execution_allowed"])
        self.assertIsNone(self.bar(5, (3.1, 3.4, 3, 3.3)))
        for i in range(10, 300, 5):
            receipt = self.bar(i)
        self.assertEqual(receipt["bars"], {"10s": 30, "1m": 5, "5m": 1})
        self.assertEqual(self.stream._bars[300][-1][2], 6000)
        self.assertFalse(self.stream.review(stamp(301))["execution_allowed"])
        for when in (300, 310):
            with self.assertRaises(ValueError):
                self.stream.review(stamp(when))

    def test_inflight_review_survives_first_half_of_next_candle(self):
        # CHART_REVIEW can be journaled after the next TRADES_5S callback
        # when review started at +61s and the worker finished at +66s.
        for offset in range(0, 60, 5):
            self.bar(offset)
        snapshot = self.stream.snapshot()
        self.assertIsNone(self.bar(60, (90, 99, 85, 91)))
        for when in (61, 66):
            self.assertEqual(self.stream.frames_at(stamp(when)), snapshot.frames_at(stamp(when)))
        with self.assertRaisesRegex(ValueError, "no current close"):
            self.stream.frames_at(stamp(60.1))  # before the final receipt
        with self.assertRaisesRegex(ValueError, "no current close"):
            self.stream.frames_at(stamp(70))  # next boundary, still missing its second half
        self.bar(65)
        with self.assertRaisesRegex(ValueError, "no current close"):
            self.stream.frames_at(stamp(66))  # cannot use a later completed candle

    def test_missing_half_does_not_create_a_bar(self):
        self.assertIsNone(self.bar(5))
        self.bar(10)
        self.bar(15)
        self.bar(20)
        self.bar(30)
        receipt = self.bar(35)
        self.assertEqual(receipt["bars"]["10s"], 1)
        for i in range(40, 60, 5):
            receipt = self.bar(i)
        self.assertEqual(receipt["bars"]["1m"], 0)
        with self.assertRaises(ValueError):
            self.stream.review(stamp(61))

    def test_ignore_idle_prices_and_do_not_bridge_idle_slots(self):
        self.bar(0, (1, 1, 1, 1), size=0)
        self.assertEqual(self.bar(5)["ohlc"], (3, 3.2, 2.9, 3.1))
        self.bar(10, size=0)
        self.assertIsNone(self.bar(15, size=0))
        self.bar(20)
        self.assertEqual(self.bar(25)["bars"]["10s"], 1)

    def test_minute_aggregates_confirmed_idle_slots_without_fabricating_ten_second_bars(self):
        for offset in range(0, 130, 5):
            if offset in (10, 15, 110, 115):
                self.assertIsNone(self.bar(offset, (99, 100, 98, 99), size=0))
            else:
                receipt = self.bar(offset)
        self.assertEqual(receipt["bars"], {"10s": 1, "1m": 2, "5m": 0})
        for minute in self.stream._bars[60]:
            self.assertEqual(minute[1:], ((3, 3.2, 2.9, 3.1), 1000))
        self.assertEqual(self.stream.review(stamp(131))["bars"]["1m"], 2)

    def test_missing_tick_is_not_idle_and_five_minute_needs_five_complete_minutes(self):
        for offset in range(0, 600, 5):
            if offset == 35:
                continue
            receipt = self.bar(offset, size=0 if offset % 60 in (10, 15) else 100)
            if offset == 295:
                self.assertEqual(receipt["bars"]["1m"], 4)
                self.assertEqual(receipt["bars"]["5m"], 0)
        self.assertEqual(receipt["bars"]["5m"], 1)
        self.assertEqual(self.stream._bars[300][-1][2], 5000)

    def test_stream_review_only_emits_distinct_events_at_current_close(self):
        from unittest.mock import patch
        for offset in range(0, 70, 5):
            self.bar(offset)
        prior = dict(event_id="42:ABCD:1m:old", bar_close_utc=stamp(60))
        current = dict(event_id="42:ABCD:10s:current", bar_close_utc=stamp(70))
        other = dict(event_id="42:BULL_FLAG:10s:current", bar_close_utc=stamp(70))
        events = [prior, current, dict(current), other]
        with patch("src.strategies.ross_momentum.observation_replay.review",
                   return_value=({"triggers": events}, [])):
            result = self.stream.review(stamp(71))
            events.append(dict(current, trigger_cents=888))
            with self.assertRaisesRegex(ValueError, "conflicting stream trigger"):
                self.stream.review(stamp(71))
        self.assertEqual(result["triggers"], [current, other])

    def test_wrong_contract_stream_or_clock_and_invalid_data(self):
        for req, epoch in ((9, 72), (8, 71), (9.0, 71)):
            with self.assertRaises(ValueError):
                self.stream.push(req, epoch, NOW, 3, 3, 3, 3, 1, stamp(5))
        for kwargs in (dict(size=True), dict(size=0.5), dict(size=float("inf")),
                       dict(prices=(2, 3, 1, 4)), dict(delay=-0.01)):
            with self.assertRaises(ValueError):
                self.bar(0, **kwargs)
        self.bar(0)
        with self.assertRaises(ValueError):
            self.bar(0, size=101)
        with self.assertRaises(ValueError):
            self.bar(5)

    def test_seed_bound_to_epoch_before_first_stream_close(self):
        records = {}
        for kind, seconds, size in (("minute", 60, "1 min"), ("ten_second", 10, "10 secs")):
            records[kind] = dict(symbol="XYZ", con_id=42, connection_epoch=71, kind=kind, bar_size=size,
                                 state="COMPLETE", what="TRADES", use_rth=0, requested_utc=stamp(0),
                                 ended_utc=stamp(1), items=[
                                     dict(date=str(NOW-i*seconds), ohlc=[3, 3.2, 2.9, 3.1],
                                          volume=str(seconds*20), received_utc=stamp(1))
                                     for i in range(30, 0, -1)])
        records["minute"]["connection_epoch"] = 70
        with self.assertRaises(ValueError):
            self.stream.seed(records, stamp(1))
        records["minute"]["connection_epoch"] = 71
        self.stream.seed(records, stamp(1))
        self.bar(0)
        receipt = self.bar(5)
        self.assertEqual(receipt["bars"]["10s"], 31)
        self.assertEqual(self.stream.review(stamp(11))["lane"], "E2_STREAM_STUDY")


class FeedTest(TestCase):
    def setUp(self):
        from collections import deque
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.strategies.ross_momentum.observation_feed import FocusBars
        self.api = Mock(epoch=72)
        self.starts = deque()
        self.feed = FocusBars(self.api, self.starts)
        self.addCleanup(self.feed.close)
        self.group = {i: (i, SimpleNamespace(conId=i, symbol="T"+str(i), exchange="NASDAQ"))
                      for i in range(1, 8)}

    def test_top_five_one_per_contract_and_retirement(self):
        for t in range(20):
            self.feed.step(self.group, t)
        self.assertEqual(self.api.reqRealTimeBars.call_count, 5)
        for call in self.api.reqRealTimeBars.call_args_list:
            self.assertEqual(call.args[2:], (5, "TRADES", False, []))
            self.assertEqual(call.args[1].exchange, "SMART")
        self.assertEqual(self.group[1][1].exchange, "NASDAQ")
        self.feed.step({}, 21)
        self.api.cancelRealTimeBars.assert_called_once_with(800001)
        self.feed.bar(800001, NOW, 3, 3, 3, 3, 1, stamp(5))
        self.assertEqual(self.feed.drain()[-1]["kind"], "CANCEL")

    def test_launch_rank_order_with_one_start_per_poll_and_small_jitter(self):
        shuffled = dict(reversed(list(self.group.items())))
        for t in (0, .15, .99, 2, 2.98, 4):
            self.feed.step(shuffled, t)
        self.assertEqual([call.args[1].conId for call in self.api.reqRealTimeBars.call_args_list],
                         [1, 2, 3, 4, 5])

    def test_silent_stream_retires_and_restarts_within_budget(self):
        group = {1: self.group[1]}
        self.feed.step(group, 0)
        self.feed.step(group, 30)
        self.api.cancelRealTimeBars.assert_called_once_with(800001)
        self.feed.bar(800001, NOW, 3, 3, 3, 3, 1, stamp(5))
        self.assertEqual([x["kind"] for x in self.feed.drain()], ["REQUEST", "STREAM_STALLED", "CANCEL"])
        self.feed.step(group, 34)
        self.assertFalse(self.feed.active)
        self.starts.extend([0] * 19)
        self.feed.step(group, 35)
        self.assertFalse(self.feed.active)
        self.feed.step(group, 601)
        self.assertEqual(list(self.feed.active), [800002])

    def test_advancing_expired_bars_recycle_only_delayed_contract(self):
        from unittest.mock import patch
        group = {i: self.group[i] for i in (1, 2)}
        self.feed.step(group, 0)
        self.feed.step(group, 1)
        for t in range(5, 31, 5):
            with patch("src.strategies.ross_momentum.observation_feed.monotonic", return_value=t):
                for rid, lag in ((800001, 10), (800002, 0)):
                    self.feed.bar(rid, NOW+t-5, 3, 3, 3, 3, 0, stamp(t+lag))
            self.feed.step(group, t)
        self.api.cancelRealTimeBars.assert_called_once_with(800001)
        stalled, = [e for e in self.feed.drain() if e["kind"] == "STREAM_STALLED"]
        self.assertEqual((stalled["reason"], stalled["silent_seconds"]), ("DELAYED", 0))
        self.assertEqual(stalled["seconds_without_timely_bar"], 30)
        self.feed.step(group, 34)
        self.assertEqual(list(self.feed.active), [800002])
        self.feed.step(group, 35)
        self.assertEqual(list(self.feed.active), [800002, 800003])
        self.assertEqual(list(self.starts), [0, 1, 35])

    def test_backlog_catching_up_before_deadline_preserves_subscription(self):
        from unittest.mock import patch
        group = {1: self.group[1]}
        self.feed.step(group, 0)
        for t, lag in ((5, 12), (10, 10), (15, 9.9)):
            with patch("src.strategies.ross_momentum.observation_feed.monotonic", return_value=t):
                self.feed.bar(800001, NOW+t-5, 3, 3, 3, 3, 0, stamp(t+lag))
        self.feed.step(group, 30)
        self.api.cancelRealTimeBars.assert_not_called()

    def test_idle_progress_but_duplicate_does_not_extend_deadline(self):
        from unittest.mock import patch
        group = {1: self.group[1]}
        self.feed.step(group, 0)
        with patch("src.strategies.ross_momentum.observation_feed.monotonic", return_value=10):
            self.feed.bar(800001, NOW, 3, 3, 3, 3, 0, stamp(5))
        self.feed.step(group, 30)
        self.assertIn(800001, self.feed.active)
        self.feed.bar(800001, NOW, 3, 3, 3, 3, 0, stamp(32))
        self.feed.step(group, 40)
        self.assertFalse(self.feed.active)

    def test_reconnect_budget_and_error_cooldown(self):
        self.starts.extend([0] * 20)
        self.feed.step(self.group, 600)
        self.api.reqRealTimeBars.assert_not_called()
        self.feed.step(self.group, 601)
        self.feed.error(800001, 354)
        self.feed.step(self.group, 604)
        self.feed.step({1: self.group[1]}, 605)
        self.api.reqRealTimeBars.assert_called_once()
        self.assertIn("IB_ERROR", [r["kind"] for r in self.feed.drain()])

    def test_worker_receives_exact_closes_and_drains(self):
        from unittest.mock import patch
        self.feed.step(self.group, 1)
        with patch("src.strategies.ross_momentum.observation_feed.utc", return_value=stamp(61)):
            for offset in range(0, 60, 5):
                self.feed.bar(800001, NOW+offset, 3, 3, 3, 3, Decimal(42), stamp(offset+5))
                if offset % 10:
                    self.feed.pending[800001].result(timeout=10)
        events = self.feed.drain()
        self.assertEqual(sum(e["kind"] == "TRADES_5S" for e in events), 12)
        self.assertEqual(sum(e["kind"] == "CLOSE_10S" for e in events), 6)
        self.assertEqual(events[-1]["kind"], "CHART_REVIEW", events[-1])
        self.assertTrue(all(e["execution_allowed"] is False for e in events))
        json.dumps(events, allow_nan=False)
        self.assertEqual(self.feed.drain(), [])

    def test_fresh_book_after_review_expires_without_promotion(self):
        self.feed.step(self.group, 1)
        stream = self.feed.active[800001]
        trigger = dict(bar_close_utc=stamp(0), trigger_cents=310, stop_cents=303)
        self.feed.waiting["one"] = (stream, trigger, stamp(0.5))
        row = dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-5),
                   bid=3.1, ask=3.11, bid_received_utc=stamp(-0.1), ask_received_utc=stamp(1),
                   market_data_type=1, market_data_type_received_utc=stamp(-3),
                   last_trade_epoch=NOW+1, last_trade_epoch_received_utc=stamp(1), time_utc=stamp(1))
        at = datetime.fromisoformat(stamp(1))
        self.feed.quotes([row], at)
        self.assertIn("one", self.feed.waiting)
        row["bid_received_utc"] = stamp(1)
        for bid in (3.01, 3.10):
            self.feed.quotes([dict(row, connection_epoch=71, bid=bid)], at)
            self.assertIn("one", self.feed.waiting)
        self.feed.quotes([row], at)
        study = self.feed.drain()[-1]
        self.assertEqual(study["kind"], "FRESH_BOOK_STUDY")
        self.assertFalse(study["execution_allowed"])
        self.assertTrue(study["ask_above_trigger"])
        self.feed.waiting["two"] = (stream, trigger, stamp(0.5))
        self.feed.quotes([row], datetime.fromisoformat(stamp(10)))
        self.assertEqual(self.feed.drain()[-1]["kind"], "NO_FRESH_BOOK")

    def test_below_trigger_quote_waits_for_real_cross_and_cannot_reuse_predecision_book(self):
        self.feed.step(self.group, 1)
        stream = self.feed.active[800001]
        trigger = dict(bar_close_utc=stamp(0), trigger_cents=310, stop_cents=303)
        self.feed.waiting["one"] = (stream, trigger, stamp(.5))
        for second, bid, ask, received in [(1,3.09,3.10,1),(2,3.1,3.11,.2),(4,3.1,3.11,4)]:
            row = dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-5),
                       bid=bid, ask=ask, bid_received_utc=stamp(received), ask_received_utc=stamp(received),
                       market_data_type=1, market_data_type_received_utc=stamp(-3),
                       last_trade_epoch=NOW+second, last_trade_epoch_received_utc=stamp(second),
                       time_utc=stamp(second))
            self.feed.quotes([row], datetime.fromisoformat(stamp(second)))
            self.assertEqual("one" in self.feed.waiting, second < 4)
        events = self.feed.drain()
        self.assertEqual([e["kind"] for e in events],
                         ["REQUEST", "ASK_NOT_ABOVE_TRIGGER", "FRESH_BOOK_STUDY"])
        self.assertEqual(events[-1]["lag_seconds"], 4)
        self.assertFalse(events[-1]["execution_allowed"])

        self.feed.waiting["two"] = (stream, trigger, stamp(.5))
        self.feed.quotes([dict(row, bid=3.03)], datetime.fromisoformat(stamp(4)))
        self.assertNotIn("two", self.feed.waiting)
        self.assertEqual(self.feed.drain()[-1]["kind"], "STOP_ALREADY_BREACHED")

    def test_queued_review_yields_to_latest_traded_close(self):
        from threading import Event
        from unittest.mock import patch
        self.feed.step(self.group, 1)
        unblock, started = Event(), Event()
        def occupied():
            started.set()
            unblock.wait(5)
        self.feed.worker.submit(occupied)
        self.assertTrue(started.wait(2))
        with patch("src.strategies.ross_momentum.observation_feed.utc", return_value=stamp(21)), \
             patch.object(ClosedTradeStream, "review", return_value=dict(
                 triggers=[], risk_off=[], decision_utc=stamp(21))) as review:
            try:
                for offset in (0, 5):
                    self.feed.bar(800001, NOW+offset, 3, 3, 3, 3, 100, stamp(offset+5))
                old = self.feed.pending[800001]
                for offset in (10, 15):
                    self.feed.bar(800001, NOW+offset, 3, 3, 3, 3, 100, stamp(offset+5))
            finally:
                unblock.set()
            self.feed.pending[800001].result(timeout=2)
        self.assertTrue(old.cancelled())
        review.assert_called_once()
        reviews = [e for e in self.feed.drain() if e["kind"] == "CHART_REVIEW"]
        self.assertEqual([e["bar_close_utc"] for e in reviews], [stamp(20)])

    def test_running_review_cannot_publish_a_stale_trigger_or_drop_new_close(self):
        from threading import Event
        from unittest.mock import patch
        self.feed.step(self.group, 1)
        started, unblock = Event(), Event()
        def delayed(at):
            if not started.is_set():
                started.set()
                unblock.wait(5)
                return dict(triggers=[dict(event_id="stale", bar_close_utc=stamp(10))],
                            risk_off=[], decision_utc=at)
            return dict(triggers=[], risk_off=[], decision_utc=at)
        clock = [stamp(11)]
        with patch("src.strategies.ross_momentum.observation_feed.utc", side_effect=lambda: clock[0]), \
             patch.object(ClosedTradeStream, "review", side_effect=delayed):
            try:
                for offset in (0, 5):
                    self.feed.bar(800001, NOW+offset, 3, 3, 3, 3, 100, stamp(offset+5))
                self.assertTrue(started.wait(2))
                clock[0] = stamp(21)
                for offset in (10, 15):
                    self.feed.bar(800001, NOW+offset, 3, 3, 3, 3, 100, stamp(offset+5))
            finally:
                unblock.set()
            self.feed.pending[800001].result(timeout=2)
        self.assertFalse(self.feed.waiting)
        events = self.feed.drain()
        self.assertEqual([e["bar_close_utc"] for e in events if e["kind"] == "STALE_REVIEW"], [stamp(10)])
        self.assertEqual([e["bar_close_utc"] for e in events if e["kind"] == "CHART_REVIEW"], [stamp(20)])

    def test_worker_snapshot_isolated_from_later_callback(self):
        stream = ClosedTradeStream("XYZ", 42, 9, 71)
        for t in range(0, 60, 5):
            stream.push(9,71,NOW+t,3,3,3,3,100,stamp(t+5))
        view = stream.snapshot()
        for t in (60, 65):
            stream.push(9,71,NOW+t,3,3,3,3,100,stamp(t+5))
        self.assertEqual(len(view.frames_at(stamp(61))["10s"]), 6)
        self.assertEqual(len(stream.frames_at(stamp(71))["10s"]), 7)

    def test_book_before_volume_preserves_later_complete_sample_and_stop_veto(self):
        self.feed.step(self.group, 1)
        stream = self.feed.active[800001]
        trigger = dict(bar_close_utc=stamp(0), trigger_cents=310, stop_cents=303)
        row = dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-5),
                   bid=3.10, ask=3.11, bid_received_utc=stamp(1), ask_received_utc=stamp(1),
                   market_data_type=1, market_data_type_received_utc=stamp(-3),
                   last_trade_epoch=NOW+1, last_trade_epoch_received_utc=stamp(1), time_utc=stamp(1))
        self.feed.waiting["one"] = (stream, trigger, stamp(.5))
        self.feed.waiting["two"] = (stream, dict(trigger, stop_cents=310), stamp(.5))
        for second in (1, 2):
            row.update(time_utc=stamp(second), complete=(second == 2))
            self.feed.quotes([row], datetime.fromisoformat(stamp(second)),
                             complete_sample=lambda q: q["complete"])
        self.assertFalse(self.feed.waiting)
        events = self.feed.drain()
        self.assertEqual([e["kind"] for e in events],
                         ["REQUEST", "BOOK_WAIT_SAMPLE", "STOP_ALREADY_BREACHED", "FRESH_BOOK_STUDY"])
        self.assertEqual(events[-1]["event_id"], "one")
        self.assertEqual(events[-1]["frozen_utc"], stamp(2))

    def test_cached_trade_before_connection_neither_promotes_nor_vetoes(self):
        self.api.epoch = NOW * 10**9 - 500_000_000
        self.feed.step(self.group, 1)
        stream = self.feed.active[800001]
        trigger = dict(bar_close_utc=stamp(0), trigger_cents=310, stop_cents=303)
        self.feed.waiting["one"] = (stream, trigger, stamp(.5))
        row = dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-.25),
                   bid=3.10, ask=3.11, bid_received_utc=stamp(1), ask_received_utc=stamp(1),
                   market_data_type=1, market_data_type_received_utc=stamp(0),
                   last_trade_epoch=NOW+1, last_trade_epoch_received_utc=stamp(1), time_utc=stamp(1))
        at = datetime.fromisoformat(stamp(1))
        for change in (dict(last_trade_epoch=NOW-1), dict(last_trade_epoch=NOW-1, bid=3.01),
                       dict(connection_start_utc=stamp(0)), dict(connection_start_utc=None),
                       dict(connection_epoch=float(stream.epoch))):
            self.feed.quotes([dict(row, **change)], at)
            self.assertIn("one", self.feed.waiting)
        self.feed.quotes([dict(row, connection_epoch=stream.epoch)], at)
        self.assertEqual([r["kind"] for r in self.feed.drain()], ["REQUEST", "FRESH_BOOK_STUDY"])
        self.assertFalse(self.feed.waiting)

    def test_one_batch_preserves_wait_then_stop_or_completion_for_each_setup(self):
        self.feed.step(self.group, 1)
        stream = self.feed.active[800001]
        for key, stop in (("tight", 305), ("wide", 300)):
            trigger = dict(bar_close_utc=stamp(0), trigger_cents=310, stop_cents=stop)
            self.feed.waiting[key] = (stream, trigger, stamp(.5))

        def book(t, bid, ask, complete):
            return dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-5),
                        bid=bid, ask=ask, bid_received_utc=stamp(t), ask_received_utc=stamp(t),
                        market_data_type=1, market_data_type_received_utc=stamp(-3),
                        last_trade_epoch=NOW+1, last_trade_epoch_received_utc=stamp(t),
                        time_utc=stamp(t), complete=complete)

        # The generator must serve both triggers. Later entry evidence must
        # never replace an earlier stop on the tighter setup.
        rows = [book(1, 3.10, 3.11, False), book(1.25, 3.05, 3.09, True),
                book(1.5, 3.11, 3.12, True), book(2, 3.12, 3.13, True)]
        self.feed.quotes(reversed(rows), datetime.fromisoformat(stamp(2)),
                         complete_sample=lambda r: r["complete"])
        events = self.feed.drain()[1:]
        self.assertEqual([(r["event_id"], r["kind"]) for r in events], [
            ("tight", "BOOK_WAIT_SAMPLE"), ("tight", "STOP_ALREADY_BREACHED"),
            ("wide", "BOOK_WAIT_SAMPLE"), ("wide", "ASK_NOT_ABOVE_TRIGGER"),
            ("wide", "FRESH_BOOK_STUDY")])
        self.assertEqual(events[-1]["lag_seconds"], 1.5)
        self.assertFalse(self.feed.waiting)
        self.assertTrue(all(e["execution_allowed"] is False for e in events))

        self.feed.waiting["tie"] = (stream, trigger, stamp(.5))
        self.feed.quotes([rows[-1], book(2, 3.00, 3.12, True)], datetime.fromisoformat(stamp(2)))
        event, = self.feed.drain()
        self.assertEqual(event["kind"], "STOP_ALREADY_BREACHED")

        self.feed.waiting["conflict"] = (stream, trigger, stamp(.5))
        self.feed.quotes([rows[-1], book(2, 3.09, 3.10, True)], datetime.fromisoformat(stamp(2)))
        self.assertIn("conflict", self.feed.waiting)
        self.assertFalse(self.feed.drain())
        self.feed.quotes([book(2.5, 3.12, 3.13, True)], datetime.fromisoformat(stamp(2.5)))
        recovered, = self.feed.drain()
        self.assertEqual(recovered["kind"], "FRESH_BOOK_STUDY")
        self.assertEqual(recovered["lag_seconds"], 2.5)


def test_prepare_promote_without_reviewing_standby_closes():
    from collections import deque
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    from src.strategies.ross_momentum.observation_feed import FocusBars
    api = Mock(epoch=71)
    feed = FocusBars(api, deque(), prepare=True)
    stock = SimpleNamespace(conId=42, symbol="XYZ", exchange="NASDAQ")
    try:
        feed.step({42: (6, stock)}, 0, observed_utc=stamp(0))
        with patch.object(feed.worker, "submit") as submit:
            for t in range(0, 60, 5):
                feed.bar(800001, NOW+t, 3, 3, 3, 3, 100, stamp(t+5))
            assert not submit.called
            assert feed.drain()[-1]["bars"]["1m"] == 1
            feed.step({42: (5, stock)}, 71, observed_utc=stamp(71))
            for t in (60, 65):
                feed.bar(800001, NOW+t, 3, 3, 3, 3, 100, stamp(72))
            assert not submit.called
            for t in (70, 75):
                feed.bar(800001, NOW+t, 3, 3, 3, 3, 100, stamp(t+5))
            assert submit.call_count == 1 and submit.call_args.args[2]["bars"]["1m"] == 1
            assert api.reqRealTimeBars.call_count == 1
            feed.step({42: (6, stock)}, 81, observed_utc=stamp(81))
            feed.step({42: (4, stock)}, 82, observed_utc=stamp(82))
            _, _, row, generation = submit.call_args.args
            snapshot = Mock(request_id=800001, symbol="XYZ", con_id=42, epoch=71)
            snapshot.review.return_value = dict(triggers=[], risk_off=[], decision_utc=stamp(81))
            feed.evaluate(snapshot, row, generation)
            assert feed.drain()[-1]["kind"] == "RETIRED_REVIEW"
    finally:
        feed.close()


def test_standby_reserves_focus_starts_and_backs_off_on_error():
    from collections import deque
    from types import SimpleNamespace
    from unittest.mock import Mock
    from src.strategies.ross_momentum.observation_feed import FocusBars
    api = Mock(epoch=71)
    feed = FocusBars(api, deque([0]*15), prepare=True)
    stock = SimpleNamespace(conId=42, symbol="XYZ")
    try:
        feed.step({42: (6, stock)}, 1)
        assert not feed.active
        feed.step({42: (6, stock)}, 602)
        feed.error(800001, 354)
        feed.step({42: (6, stock)}, 604)
        assert not feed.active and not feed.prepare
    finally:
        feed.close()
