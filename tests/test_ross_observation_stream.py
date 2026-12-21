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
        trigger = dict(bar_close_utc=stamp(0), trigger_cents=310)
        self.feed.waiting["one"] = (stream, trigger, stamp(0.5))
        row = dict(symbol="T1", con_id=1, stream_id=123, requested_utc=stamp(-5),
                   bid=3.1, ask=3.11, bid_received_utc=stamp(-0.1), ask_received_utc=stamp(1),
                   market_data_type=1, market_data_type_received_utc=stamp(-3),
                   last_trade_epoch=NOW+1, last_trade_epoch_received_utc=stamp(1), time_utc=stamp(1))
        at = datetime.fromisoformat(stamp(1))
        self.feed.quotes([row], at)
        self.assertIn("one", self.feed.waiting)
        row["bid_received_utc"] = stamp(1)
        self.feed.quotes([row], at)
        study = self.feed.drain()[-1]
        self.assertEqual(study["kind"], "FRESH_BOOK_STUDY")
        self.assertFalse(study["execution_allowed"])
        self.assertTrue(study["ask_above_trigger"])
        self.feed.waiting["two"] = (stream, trigger, stamp(0.5))
        self.feed.quotes([row], datetime.fromisoformat(stamp(10)))
        self.assertEqual(self.feed.drain()[-1]["kind"], "NO_FRESH_BOOK")
