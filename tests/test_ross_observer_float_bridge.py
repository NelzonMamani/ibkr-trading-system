import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from src.strategies.ross_momentum.observer_float_bridge import collect


class ObserverFloatBridgeTest(TestCase):
    def setUp(self):
        self.t = datetime.now(timezone.utc)
        self.base = dict(symbol="XYZ", con_id=42, rank=1)
        self.stats = dict(self.base, provider="STOCKANALYSIS", shares=8_000_000, display="8.00M",
                          url="https://stockanalysis.com/stocks/xyz/statistics/", page_sha256="1"*64,
                          requested_utc=self.t.isoformat(), received_utc=self.t.isoformat())
        self.failed = dict(self.base, provider="FINVIZ", issue="HTTPError")
        self.candidate = dict(self.base, float_receipts=[self.stats, self.failed])

    def test_capture_failures_are_not_retried_and_database_is_disposable(self):
        from src.market_data.float_provider import FloatProvider
        with patch.object(FloatProvider, "provider_finviz") as finviz, patch.object(
                FloatProvider, "provider_yahoo", autospec=True, return_value=(8_000_000, "OK")) as yahoo:
            data = [self.candidate, self.candidate]
            before = json.dumps(data)
            result, = collect(data)
            finviz.assert_not_called()
            yahoo.assert_called_once()
            self.assertFalse(Path(yahoo.call_args.args[0].sqlite_path).exists())
            self.assertEqual(before, json.dumps(data))
            self.assertEqual(result["state"], "NOMINAL_MATCH_ONLY")
            self.assertFalse(result["execution_allowed"])
            json.dumps(result, allow_nan=False)

    def test_connections_close_even_when_references_are_retained(self):
        import sqlite3
        from tempfile import TemporaryDirectory
        from src.market_data.float_provider import FloatProvider
        connect = sqlite3.connect
        held = []

        def retain(*args, **kwargs):
            held.append(connect(*args, **kwargs))
            return held[-1]

        with TemporaryDirectory() as root, patch("src.market_data.float_provider.sqlite3.connect", retain):
            provider = FloatProvider(cache_path=Path(root)/"float.json", sqlite_path=str(Path(root)/"float.db"))
            provider._upsert_db("XYZ", 123456, "TEST")
            self.assertIsNotNone(provider._get_db_float("XYZ"))
            self.assertGreaterEqual(len(held), 3)
            for connection in held:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

    def test_no_network_and_no_cache_in_offline_mode(self):
        with patch("src.market_data.float_provider.FloatProvider") as cls:
            for allowed in (False, 1, "yes"):
                result, = collect([self.candidate], network_allowed=allowed)
                self.assertEqual(result["state"], "SINGLE_SOURCE")
            cls.assert_not_called()

    def test_ambiguous_identity_never_dispatched(self):
        with patch("src.market_data.float_provider.FloatProvider") as cls:
            data = [self.base, dict(self.base, con_id=43), dict(self.base, symbol="ZZZ")]
            self.assertEqual([r["state"] for r in collect(data)], ["AMBIGUOUS_IDENTITY"]*3)
            cls.return_value.provider_yahoo.assert_not_called()
            cls.return_value.provider_finviz.assert_not_called()

    def test_missing_and_stale_prices_never_substitute_for_provider_page(self):
        with patch("src.market_data.float_provider.FloatProvider") as cls:
            provider = cls.return_value
            provider.provider_yahoo.return_value = (8_000_000, "OK")
            for change in (dict(url="bad"), dict(requested_utc=(self.t-timedelta(minutes=3)).isoformat()),
                           dict(con_id=43), dict(display="9.00M")):
                result, = collect([dict(self.base, float_receipts=[dict(self.stats, **change), self.failed])])
                self.assertEqual(result["state"], "SINGLE_SOURCE")
            provider.provider_yahoo.return_value = (12_000_000, "OK")
            self.assertEqual(collect([self.candidate])[0]["state"], "CONFLICT")
            provider.provider_yahoo.return_value = (20_000_000, "OK")
            self.stats.update(shares=20_000_000, display="20.00M")
            self.assertEqual(collect([self.candidate])[0]["state"], "PRECISION_UNCERTAIN")
            provider.provider_yahoo.side_effect = TimeoutError()
            self.assertEqual(collect([self.candidate])[0]["state"], "SINGLE_SOURCE")

    def test_no_receipts_dispatch_both_only_once(self):
        with patch("src.market_data.float_provider.FloatProvider") as cls:
            provider = cls.return_value
            provider.provider_yahoo.return_value = (True, "OK")
            provider.provider_finviz.return_value = (150000, "OK")
            result, = collect([self.base, self.base])
            self.assertEqual(result["state"], "SINGLE_SOURCE")
            provider.provider_yahoo.assert_called_once_with("XYZ")
            provider.provider_finviz.assert_called_once_with("XYZ")
