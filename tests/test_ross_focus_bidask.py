from datetime import datetime, timedelta, timezone
from threading import RLock
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock
from src.strategies.ross_momentum.focus_bidask import FocusBidAsk
from src.strategies.ross_momentum.observation_replay import usable
from src.market_data.ross_book_clock import book_rejection


def clock(n):
    return datetime(2026, 12, 22, 15, tzinfo=timezone.utc) + timedelta(seconds=n)


class Books(TestCase):
    def setUp(self):
        self.row = dict(
            symbol="XYZ",
            con_id=42,
            stream_id=8,
            request_id=8,
            market_data_type=1,
            requested_utc=clock(-10).isoformat(),
            market_data_type_received_utc=clock(-9).isoformat(),
            bid=1,
            ask=1.04,
            bid_received_utc=clock(-6).isoformat(),
            ask_received_utc=clock(-4).isoformat(),
            last_trade_epoch=int(clock(1).timestamp()),
            last_trade_epoch_received_utc=clock(1.1).isoformat(),
            frozen_utc=clock(1.5).isoformat(),
        )
        self.api = NS(
            lock=RLock(),
            active={8: self.row},
            epoch=11,
            reqTickByTickData=Mock(),
            cancelTickByTickData=Mock(),
            quote_journal=Mock(),
        )
        self.group = {42: (1, NS(symbol="XYZ", conId=42))}
        self.book = FocusBidAsk(self.api, {})
        self.book.step(self.group, {42: 8}, 100, clock(0))
        self.rid = self.api.reqTickByTickData.call_args.args[0]

    def tick(self, n=1, size=10):
        self.book.receive(
            self.rid, int(clock(n).timestamp()), 1.01, 1.02, 10, size, None, lambda: clock(1.1)
        )

    def test_atomic(self):
        self.tick()
        q = self.book.project(self.row, clock(1.5))
        self.assertEqual(usable(dict(q, direct_quote=q), direct=True)[1:3], (101, 102))
        self.assertEqual(self.row["bid"], q["primary_bid"])
        self.api.quote_journal.record.assert_called_once()
        self.assertIs(self.book.project(self.row, clock(3.01)), self.row)

    def test_independent_clocks(self):
        self.assertIsNone(book_rejection(clock(-2), clock(0), clock(0)))
        for t in [clock(-2.01), clock(1), None, "bad", datetime(2026, 1, 1)]:
            self.assertTrue(book_rejection(t, clock(0), clock(0)))
            self.assertTrue(book_rejection(clock(0), t, clock(0)))

    def test_invalid(self):
        for n, size in [(1, 0), (2, 10), (1, "NaN")]:
            self.tick(n, size)
            self.assertIs(self.book.project(self.row, clock(1.5)), self.row)

    def test_guard(self):
        self.tick()
        for delta in [
            dict(stream_id=9),
            dict(market_data_type=3),
            dict(broker_error=1),
            dict(bid_received_utc=clock(1.2).isoformat()),
            dict(symbol="OLD"),
        ]:
            row = dict(self.row, **delta)
            self.assertIs(self.book.project(row, clock(1.5)), row)

    def test_retired(self):
        self.tick()
        self.book.step({}, {}, 101, clock(1))
        self.tick()
        self.book.step(self.group, {42: 8}, 102, clock(2))
        self.assertFalse(self.book.latest)
        self.api.reqTickByTickData.assert_called_once()
        self.api.cancelTickByTickData.assert_called_once_with(self.rid)

    def test_denied(self):
        self.book.error(self.rid)
        self.tick()
        for n in [1, 20, 290]:
            self.book.step(self.group, {42: 8}, 100 + n, clock(n))
        self.api.reqTickByTickData.assert_called_once()
        self.assertFalse(self.book.latest)
