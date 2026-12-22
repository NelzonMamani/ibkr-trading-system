from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from src.strategies.ross_momentum import observer_float_cache as cache
from src.strategies.ross_momentum.observer_float_bridge import _review


class CacheTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "receipts.db"
        patcher = patch.dict("os.environ", {"ROSS_FLOAT_DB": str(self.path), "ROSS_FMP_API_KEY": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc)
        self.item = dict(provider="YAHOO", shares=8000000, status="OK",
                         received_utc=self.now.isoformat(), requested_utc=self.now.isoformat())
        self.fetch = Mock(return_value=self.item)

    def get(self, cid=42):
        return cache.lookup("YAHOO", "XYZ", cid, self.fetch)

    def test_reopen_and_expire_preserve_original_clock(self):
        self.get()
        with patch.object(cache.time, "time", return_value=self.now.timestamp()+86399):
            cached = self.get()
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["received_utc"], self.item["received_utc"])
            self.fetch.assert_called_once()
        with patch.object(cache.time, "time", return_value=self.now.timestamp()+86401):
            self.assertEqual(self.get()["issue"], "INVALID_CLOCK")
        self.assertEqual(self.fetch.call_count, 2)

    def test_invalidate_and_distinct_contract(self):
        self.get()
        cache.invalidate("XYZ", 42)
        with patch.object(cache.time, "time", return_value=self.now.timestamp()+5):
            self.assertNotIn("cached", self.get())
        with patch.object(cache.time, "time", return_value=self.now.timestamp()+10):
            self.assertNotIn("cached", self.get(43))
        self.assertEqual(self.fetch.call_count, 3)

    def test_one_attempt_with_overlapping_workers(self):
        def fetch():
            self.assertEqual(self.get()["issue"], "IN_FLIGHT")
            return self.item
        self.fetch.side_effect = fetch
        self.get()
        self.fetch.assert_called_once()

    def test_provider_cooldown_crosses_contracts_and_respects_retry_after(self):
        self.fetch.return_value = dict(provider="YAHOO", issue="HTTPError", http_status=429,
                                       retry_after_s=7200)
        self.get()
        with patch.object(cache.time, "time", return_value=self.now.timestamp()+4000):
            self.assertEqual(self.get(99)["issue"], "PROVIDER_COOLDOWN")
            self.fetch.assert_called_once()
            other = dict(self.item, provider="FINVIZ")
            self.assertEqual(cache.lookup("FINVIZ", "XYZ", 42, lambda: other)["shares"], 8000000)

    def test_research_lookup_reuses_yahoo_without_granting_freshness(self):
        provider = Mock()
        provider.provider_yahoo.return_value = (8000000, "OK")
        receipts = [dict(symbol="XYZ", con_id=42, provider="FINVIZ", issue="HTTPError")]
        _review("XYZ", 42, receipts, provider, True)
        review = _review("XYZ", 42, receipts, provider, True)
        provider.provider_yahoo.assert_called_once()
        self.assertEqual(review["cached_shares"], {"YAHOO": 8000000})
        self.assertEqual(review["state"], "UNAVAILABLE")
        self.assertFalse(review["execution_allowed"])

    def test_failed_requests_are_cached_briefly(self):
        self.fetch.side_effect = TimeoutError()
        self.get()
        self.assertTrue(self.get()["cached"])
        self.fetch.assert_called_once()

    def test_invalidation_during_fetch_does_not_restore_old_shares(self):
        def fetch():
            cache.invalidate("XYZ", 42)
            return self.item
        self.fetch.side_effect = fetch
        self.assertEqual(self.get()["issue"], "INVALIDATED")

    def test_prep_prioritises_focus_and_does_not_refetch_during_capture(self):
        from threading import Event
        stop = Event()
        def page(symbol, cid, name):
            return [dict(self.item, provider=name)]
        fetch = Mock(side_effect=page)
        leaders = [(2, "XYZ", 42), (1, "ABC", 11), (3, "XYZ", 42), (None, "PIN", 32)]
        batches = []
        def review(batch):
            batches.append(batch)
            stop.set()
        t = self.now.timestamp()
        with patch.object(cache.time, "time", side_effect=(t+i*2 for i in range(50))):
            cache.prepare(lambda: leaders, fetch, review, t+300, stop, clock=lambda: t)
            self.assertEqual([c["symbol"] for c in batches[0]], ["ABC", "XYZ"])
            for name in ("FINVIZ", "STOCKANALYSIS"):
                self.assertTrue(cache.lookup(name, "XYZ", 42, self.fetch)["cached"])
        self.fetch.assert_not_called()
        self.assertEqual(fetch.call_count, 4)

    def test_no_bulk_requests_after_cutoff_or_during_late_start(self):
        from threading import Event
        for seconds in (30, 0, -300):
            leaders = Mock()
            cache.prepare(leaders, self.fetch, Mock(), 300, Event(), clock=lambda: 300-seconds)
            leaders.assert_not_called()
        stop = Event()
        stop.set()
        cache.prepare(Mock(), self.fetch, Mock(), 300, stop, clock=lambda: 0)
        self.fetch.assert_not_called()

    def test_prep_refreshes_previous_days_expiring_success_only(self):
        self.get()
        t = self.now.timestamp()+86200
        with patch.object(cache.time, "time", return_value=t):
            self.fetch.return_value = dict(self.item, received_utc=datetime.fromtimestamp(t, timezone.utc).isoformat())
            self.assertTrue(self.get()["cached"])
            refreshed = cache.lookup("YAHOO", "XYZ", 42, self.fetch, preparing=lambda: True)
            self.assertNotIn("cached", refreshed)
            self.assertTrue(self.get()["cached"])
        self.assertEqual(self.fetch.call_count, 2)
