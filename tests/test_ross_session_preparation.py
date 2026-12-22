from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import Mock

from src.market_data.float_discovery_worker import FloatDiscoveryWorker
from src.strategies.ross_momentum.session_preparation import NY, RossPreparation


class SessionPrepTest(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "watch.json"
        self.p = RossPreparation(self.path)
        self.fri = datetime(2026, 12, 18, 15, 50, tzinfo=NY)
        self.sat = self.fri + timedelta(days=1)
        self.worker = Mock()

    def test_restart_and_priority(self):
        self.p.observe(self.fri, ["RANK", "WATCH", "LEAD"], ["WATCH"], ["LEAD"])
        self.p.observe(self.sat, ["LATE"], [], ["LATE"])
        names = RossPreparation(self.path).prepare(self.sat, ["SPY", "QQQ"], lambda: self.worker)
        self.assertEqual(names, ["LEAD", "WATCH", "SPY", "QQQ"])
        tasks = [c.args for c in self.worker.enqueue_preparation.call_args_list]
        self.assertEqual([x[0] for x in tasks], ["LEAD", "WATCH", "RANK"])
        self.assertEqual(tasks[0][1], self.fri.replace(hour=16, minute=0).timestamp())
        self.assertEqual(tasks[2][1], self.sat.timestamp() - 4*86400)
        self.assertEqual(datetime.fromtimestamp(tasks[0][2], NY), datetime(2026, 12, 21, 3, 50, tzinfo=NY))

    def test_no_provider_at_open_or_premarket(self):
        for hour in (4, 9, 12, 15):
            self.assertEqual(self.p.prepare(self.fri.replace(hour=hour), ["A"], None), ["A"])

    def test_transition(self):
        self.assertFalse(self.p.entering_window(self.fri))
        self.assertTrue(self.p.entering_window(self.fri + timedelta(minutes=10)))
        self.assertFalse(self.p.entering_window(self.sat))
        self.assertFalse(self.p.entering_window(datetime(2026, 12, 21, 3, 50, tzinfo=NY)))

    def test_early_close_and_holiday(self):
        p = RossPreparation(self.path, half_days={date(2026, 12, 24)}, holidays={date(2026, 12, 25)})
        self.assertEqual(p._window(datetime(2026, 12, 24, 13, tzinfo=NY)),
                         datetime(2026, 12, 28, 3, 50, tzinfo=NY))

    def test_dst(self):
        self.assertEqual(self.p._window(datetime(2026, 3, 6, 16, tzinfo=NY)).utcoffset(),
                         timedelta(hours=-4))

    def test_invalid_and_expired(self):
        self.path.write_text("garbage")
        p = RossPreparation(self.path)
        p.observe(self.fri, ["BAD?", "SPY", "QQQ", "OK"], [], [])
        self.assertEqual(list(p._rows), ["OK"])
        p.prepare(self.sat + timedelta(days=7), [], None)

    def test_capacity(self):
        for i in range(5):
            self.p.observe(self.fri, [f"S{i}{k}" for k in range(50)], [], ["ABC"])
        self.assertEqual(len(self.p._rows), 150)
        self.assertIn("ABC", self.p._rows)


class FloatIdleTest(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.w = FloatDiscoveryWorker(root/"float.json", sqlite_path=str(root/"db"))
        self.y = self.w._provider.provider_yahoo = Mock(return_value=(12345, "OK"))
        self.f = self.w._provider.provider_finviz = Mock(return_value=(None, "ACCESS_DENIED"))
        self.now = time.time()

    def schedule(self, name="ABC", delta=60):
        self.w.enqueue_preparation(name, self.now-3600, self.now+delta)

    def test_persist_and_skip(self):
        self.schedule()
        self.schedule()
        self.w._prepare_next()
        self.assertTrue(self.w._fresh_for_prep("ABC", self.now-3600))
        self.w._prep_next = 0
        self.schedule()
        self.w._prepare_next()
        self.y.assert_called_once_with("ABC")
        self.f.assert_not_called()
        self.w._provider.cache_path.unlink()
        self.assertTrue(self.w._fresh_for_prep("ABC", self.now-3600))
        self.assertFalse(self.w._fresh_for_prep("ABC", self.now+60))

    def test_scanner_first(self):
        self.schedule()
        self.w.enqueue("XYZ")
        self.w._prepare_next()
        self.y.assert_not_called()
        self.assertTrue(self.w.enqueue("ABC"))
        self.assertFalse(self.w._prep_pending)
        self.w.shutdown()

    def test_deadline_and_stop(self):
        self.schedule(delta=-1)
        self.w._prepare_next()
        self.schedule()
        self.w.shutdown()
        self.w._prepare_next()
        self.y.assert_not_called()

    def test_backoff_does_not_replace_prior_float(self):
        self.w._provider.record_discovery("ABC", 1000, "YAHOO")
        self.y.return_value = (None, "REQUEST_ERROR")
        self.w._discover_and_cache("ABC", prep_deadline=self.now+60)
        self.w._discover_and_cache("DEF", prep_deadline=self.now+60)
        self.assertTrue(self.w._fresh_for_prep("ABC", self.now-3600))
        self.y.assert_called_once()
        self.f.assert_called_once()
        self.assertTrue(self.w.enqueue("DEF"))
        self.w.shutdown()

    def test_actual_worker_idle_then_shutdown(self):
        from threading import Event
        recorded = Event()
        store = self.w._provider.record_discovery

        def record(**kwargs):
            store(**kwargs)
            recorded.set()

        self.w._provider.record_discovery = record
        self.schedule()
        self.w.ensure_started()
        try:
            self.assertTrue(recorded.wait(5))
        finally:
            self.assertTrue(self.w.shutdown())
        self.y.assert_called_once_with("ABC")

    def test_rate_limit_does_not_repeat_fallback(self):
        self.y.return_value = (None, "FIELD_NOT_FOUND")
        self.f.return_value = (None, "RATE_LIMITED")
        for name in ("AAA", "BBB"):
            self.w._discover_and_cache(name, prep_deadline=self.now+60)
        self.assertEqual(self.y.call_count, 2)
        self.f.assert_called_once()

    def test_old_cache_refresh_fallback(self):
        self.w._provider.record_discovery("ABC", 1000, "YAHOO")
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.w._provider.sqlite_path)) as db, db:
            db.execute("UPDATE symbol_fundamentals SET last_updated='2020-01-01T00:00:00+00:00'")
        self.w._provider.cache_path.unlink()
        self.y.return_value = (None, "FIELD_NOT_FOUND")
        self.f.return_value = (2345, "OK")
        self.schedule()
        self.w._prepare_next()
        self.assertEqual(self.w._provider._load_cache()["ABC"]["float"], 2345)
